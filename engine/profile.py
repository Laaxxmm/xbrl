"""
Company-master facts from the client profile.

Most of an AOC-4 filing is company/disclosure data that does NOT come from the
financial statements: CIN, name, registered office, listing status, reporting
dates, etc. These are entered once per client (profile.json) and carried
forward. This module turns those profile values into facts in the current-year
duration context.

The profile-field -> taxonomy-element binding lives in data/profile_fields.json
(DB-validated, fail closed) so no element names are hardcoded here (rule 2).
"""

import os
import json
from decimal import Decimal, ROUND_HALF_UP

from engine.facts import Fact, derive_unit
from engine.contexts import (generate_typed_dim_contexts,
                             generate_explicit_dim_contexts, Context, ExplicitDim)
from engine.namespaces import split_qname
from matcher.normalize import normalize_label

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_FIELDS = os.path.join(REPO_ROOT, "data", "profile_fields.json")


def load_profile_fields(path: str, db) -> list:
    """Load the field->element binding, failing closed if any element is
    absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    fields = data.get("company_identity", [])
    bad = sorted(m["element"] for m in fields if db.element(m["element"]) is None)
    if bad:
        raise LookupError(
            f"profile_fields.json names elements absent from taxonomy.db: {bad}")
    return fields


def _fact_for(m, value, db, context_id):
    """Build one Fact for a {field, element} binding + value, or None."""
    if value is None or value == "":
        return None
    e = db.element(m["element"])
    unit_id, decimals = derive_unit(e["data_type"])
    if isinstance(value, bool):
        value = "true" if value else "false"
    return Fact(element=m["element"], context_id=context_id,
                value=str(value), unit_id=unit_id, decimals=decimals)


def company_facts(profile: dict, db, fields_path: str = DEFAULT_FIELDS,
                  context_id: str = "D_CY") -> list:
    """Build company-master facts from a profile dict. Each profile field
    present and non-empty becomes a fact under the current-year duration
    context (all company-identity concepts are duration)."""
    facts = []
    for m in load_profile_fields(fields_path, db):
        value = m.get("fixed")
        if value is None:
            value = profile.get(m["field"])
        if value in (None, ""):
            value = m.get("default")
        f = _fact_for(m, value, db, context_id)
        if f is not None:
            facts.append(f)
    return facts


def load_disclosure_bindings(path: str, db) -> list:
    """Load the entity-level disclosure-fact bindings, failing closed if any
    element is absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        items = json.load(f).get("disclosures", [])
    bad = sorted(m["element"] for m in items if db.element(m["element"]) is None)
    if bad:
        raise LookupError(
            f"profile_fields.json names disclosure elements absent from "
            f"taxonomy.db: {bad}")
    return items


def carry_disclosure_booleans(profile: dict, last_year_xml: str, db,
                              fields_path: str = DEFAULT_FIELDS) -> list:
    """Fill the boolean ('whether the company has …') disclosures the profile
    has not answered from last year's accepted filing. These are standing
    answers for a returning client, not figures; the caller warns so the CS can
    change any that no longer apply. Never overwrites an answer in the profile.
    Returns the element names carried."""
    from engine.load import parse_instance
    wanted = {m["element"] for m in load_disclosure_bindings(fields_path, db)
              if db.element(m["element"])["data_type"] == "booleanItemType"}
    _, contexts, _, facts, _ = parse_instance(last_year_xml)
    nondim = {c.id for c in contexts if not c.dims}
    found = {}
    for f in facts:
        if f.context_id not in nondim or f.element not in wanted:
            continue
        val = str(f.value).strip().lower()
        if val in ("true", "false"):
            found[f.element] = val == "true"
    vals = profile.setdefault("disclosures", {})
    carried = []
    for element, value in found.items():
        if element not in vals:
            vals[element] = value
            carried.append(element)
    return carried


def disclosure_facts(profile: dict, db, fields_path: str = DEFAULT_FIELDS) -> list:
    """Entity-level disclosure facts — the boolean applicability flags (CARO,
    CSR, related-party, subsidiary/JV/associate, cash-flow, >5% shareholders,
    ...), enumerations (content/cash-flow-method) and narrative/date
    disclosures. Values are CS JUDGMENT: they come from the per-client
    profile['disclosures'] map (element -> value), never defaulted in code —
    an unanswered disclosure is simply omitted (Guardrail 5). Each fact emits
    under the base context matching its taxonomy period type."""
    base_for = {"instant": "I_CY", "duration": "D_CY"}
    vals = (profile or {}).get("disclosures", {})
    facts = []
    for m in load_disclosure_bindings(fields_path, db):
        ctx = base_for[db.element(m["element"])["period_type"]]
        f = _fact_for(m, vals.get(m["element"]), db, ctx)
        if f is not None:
            facts.append(f)
    return facts


def load_nilable_bindings(path: str, db) -> list:
    """Load the nil-able monetary disclosure bindings, failing closed if any
    element (or the total it is nil with) is absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        items = json.load(f).get("nilable_monetary", [])
    names = {m["element"] for m in items} | {m["nil_with"] for m in items
                                            if m.get("nil_with")}
    bad = sorted(n for n in names if db.element(n) is None)
    if bad:
        raise LookupError(
            f"profile_fields.json names nilable elements absent from "
            f"taxonomy.db: {bad}")
    return items


def nilable_monetary_facts(profile: dict, db, filed: dict = None,
                           bs_complete: bool = False,
                           fields_path: str = DEFAULT_FIELDS):
    """Nil-able monetary disclosures (investments note, aged receivables…),
    filed only when KNOWN — never a default 0 for a company that may hold
    them (the audit found NoncurrentInvestments=0 filed for a client holding
    3,975,380). An element is filed from, in order:
      - the statements: already filed there (filed = {(element, ctx): value}
        of the confirmed primary facts) -> left to them;
      - the CS's answer in profile['nil_values'][element] (0 = confirmed nil);
      - a breakdown (binding has nil_with = its total): 0 when that total is
        filed as 0 for both years; unknown when the total is non-zero;
      - a total (no nil_with): 0 when every balance-sheet line is confirmed
        (bs_complete) and none carries it — the company has none.
    Returns (facts, unknown) — unknown lists elements left out for want of
    an answer, for the CS to see."""
    from decimal import Decimal
    base = {"instant": ["I_CY", "I_PY"], "duration": ["D_CY", "D_PY"]}
    filed = filed or {}
    vals = (profile or {}).get("nil_values", {})
    unit_id, decimals = derive_unit("monetaryItemType")

    def zero_both_years(element):
        ctxs = base[db.element(element)["period_type"]]
        got = [filed.get((element, c)) for c in ctxs]
        return all(v is not None and Decimal(str(v)) == 0 for v in got)

    facts, unknown = [], []
    for m in load_nilable_bindings(fields_path, db):
        el = m["element"]
        ctxs = base[db.element(el)["period_type"]]
        if any((el, c) in filed for c in ctxs):
            continue                                   # the statements file it
        if el in vals:
            v = _round_thousands(vals[el]) if vals[el] else 0
        elif m.get("nil_with"):
            total = m["nil_with"]
            if zero_both_years(total) or (bs_complete and not any(
                    (total, c) in filed for c in base[db.element(total)["period_type"]])):
                v = 0
            else:
                unknown.append(el)
                continue
        elif bs_complete:
            v = 0
        else:
            unknown.append(el)
            continue
        for ctx in ctxs:
            facts.append(Fact(element=el, context_id=ctx,
                              value=str(v), unit_id=unit_id, decimals=decimals))
    return facts, unknown


def trade_receivables_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """Trade-receivables security classification: the receivables total
    (CY+PY) re-tagged under ClassificationOfAssetsBasedOnSecurity(<member>) as
    gross + total, with the due-by-directors/officers/firms breakdown (nil
    here), plus the entity-level gross. Element names + axis/member live in the
    'trade_receivables_security' config (Guardrail 2); values from
    profile['trade_receivables'] {cy, py}. Returns (contexts, facts)."""
    data = (profile or {}).get("trade_receivables")
    with open(fields_path, encoding="utf-8") as f:
        cfg = json.load(f).get("trade_receivables_security")
    if not data or not cfg:
        return [], []
    axis = db.element(cfg["axis"]); mem = db.element(cfg["member"])
    elems = [cfg["gross_element"], cfg["total_element"]] + cfg["zero_elements"]
    bad = [e for e in elems if db.element(e) is None]
    if axis is None or mem is None or bad:
        raise LookupError(f"trade_receivables_security references absent: "
                          f"{[cfg['axis'], cfg['member']] + bad}")
    unit_id, decimals = derive_unit("monetaryItemType")
    dim = (ExplicitDim(axis["qname"], mem["qname"]),)
    ml = split_qname(mem["qname"])[1]
    contexts, facts = {}, []

    def fact(element, cid, value):
        facts.append(Fact(element=element, context_id=cid, value=str(value),
                          unit_id=unit_id, decimals=decimals))

    for cidbase, period, val in (("I_CY", ("instant", rp.cy_end), data.get("cy")),
                                 ("I_PY", ("instant", rp.py_end), data.get("py"))):
        if val is None:
            continue
        v = _round_thousands(val)
        fact(cfg["gross_element"], cidbase, v)          # entity-level gross
        dcid = f"{ml}_{cidbase}"
        contexts[dcid] = Context(id=dcid, entity_cin=profile.get("cin", ""),
                                 period=period, dims=dim)
        fact(cfg["gross_element"], dcid, v)
        fact(cfg["total_element"], dcid, v)
        for z in cfg["zero_elements"]:
            fact(z, dcid, 0)
    return list(contexts.values()), facts


def caro_disclosure_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """CARO / auditor-report clause disclosures: each clause's narrative under
    AuditorsQualifications…Axis with the clause's remark member (favourable /
    not-applicable / adverse — CS judgment). Element names + axis live in the
    'caro_disclosures' config (Guardrail 2); per-clause {member, text} come
    from profile['caro']. Returns (contexts, facts)."""
    with open(fields_path, encoding="utf-8") as f:
        cfg = json.load(f).get("caro_disclosures")
    data = (profile or {}).get("caro", {})
    if not cfg or not data:
        return [], []
    if db.element(cfg["axis"]) is None:
        raise LookupError(f"CARO axis {cfg['axis']!r} not in taxonomy.db")
    axis_q = db.element(cfg["axis"])["qname"]
    period = ("duration", rp.cy_start, rp.cy_end)
    contexts, facts = {}, []
    for c in cfg["clauses"]:
        el = c["element"]
        if db.element(el) is None:
            raise LookupError(f"CARO clause element {el!r} not in taxonomy.db")
        rec = data.get(el)
        if not rec or not rec.get("text") or not rec.get("member"):
            continue
        mem = db.element(rec["member"])
        if mem is None:
            raise LookupError(f"CARO remark member {rec['member']!r} not in taxonomy.db")
        ml = split_qname(mem["qname"])[1]
        cid = f"{ml}_D_CY"
        if cid not in contexts:
            contexts[cid] = Context(id=cid, entity_cin=profile.get("cin", ""),
                                    period=period,
                                    dims=(ExplicitDim(axis_q, mem["qname"]),))
        facts.append(Fact(element=el, context_id=cid, value=rec["text"]))
    return list(contexts.values()), facts


def shareholder_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """>5% shareholders schedule: per shareholder, facts under
    ClassesOfShareCapital(<class>) × NameOfShareholder(Shareholder{i}Member),
    each at the field's natural period (name/PAN/country duration, holding-%
    instant). The share class is the one from the share-capital note; the
    shareholder members are the taxonomy's indexed Shareholder{i}Member.
    Sourced from profile['shareholders']; element names live in the config
    (Guardrail 2). Returns (contexts, facts)."""
    holders = profile.get("shareholders", [])
    with open(fields_path, encoding="utf-8") as f:
        cfg = json.load(f).get("shareholder_schedule")
    if not holders or not cfg:
        return [], []
    classes = profile.get("share_capital_classes", [])
    if not classes:
        return [], []                       # need the share class member
    cls_member = db.element(classes[0]["member"])
    cax = db.element(cfg["class_axis"]); nax = db.element(cfg["name_axis"])
    bad = [cfg["class_axis"], cfg["name_axis"]] if (cax is None or nax is None) else []
    bad += [m["element"] for m in cfg["fields"] if db.element(m["element"]) is None]
    if cls_member is None or bad:
        raise LookupError(f"shareholder_schedule references absent elements: "
                          f"{[classes[0]['member']] + bad}")
    base = {"instant": ("I_CY", ("instant", rp.cy_end)),
            "duration": ("D_CY", ("duration", rp.cy_start, rp.cy_end))}
    contexts, facts = {}, []
    for i, h in enumerate(holders, start=1):
        shm = db.element(f"{cfg['member_prefix']}{i}{cfg['member_suffix']}")
        if shm is None:
            raise LookupError(f"shareholder member #{i} not in taxonomy.db")
        dims = (ExplicitDim(cax["qname"], cls_member["qname"]),
                ExplicitDim(nax["qname"], shm["qname"]))
        for m in cfg["fields"]:
            f = _fact_for(m, h.get(m["field"]), db, None)
            if f is None:
                continue
            cid_base, period = base[db.element(m["element"])["period_type"]]
            cid = f"Shareholder{i}_{cid_base}"
            if cid not in contexts:
                contexts[cid] = Context(id=cid, entity_cin=profile.get("cin", ""),
                                        period=period, dims=dims)
            f.context_id = cid
            facts.append(f)
    return list(contexts.values()), facts


def note_textblock_facts(profile: dict, db, fields_path: str = DEFAULT_FIELDS) -> list:
    """Note explanatory textblocks (accounting policies, employee benefits,
    income taxes, EPS, contingent liabilities, revenue, …) — the narrative
    HTML disclosures attached to the notes. Element names live in the
    'note_textblocks' config (Guardrail 2); HTML comes from
    profile['note_textblocks'][element]; an absent note is omitted. The
    auditor/board report textblocks are emitted separately from their DOCX."""
    base_for = {"instant": "I_CY", "duration": "D_CY"}
    with open(fields_path, encoding="utf-8") as f:
        items = json.load(f).get("note_textblocks", [])
    bad = sorted(m["element"] for m in items if db.element(m["element"]) is None)
    if bad:
        raise LookupError(f"note_textblocks names elements absent from "
                          f"taxonomy.db: {bad}")
    vals = (profile or {}).get("note_textblocks", {})
    facts = []
    for m in items:
        html = vals.get(m["element"])
        if html:
            ctx = base_for[db.element(m["element"])["period_type"]]
            facts.append(Fact(element=m["element"], context_id=ctx, value=html))
    return facts


def load_dimensional_groups(path: str, db) -> list:
    """Load the typed-dimension group bindings (directors/auditor/KMP),
    failing closed if any axis or bound element is absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        groups = json.load(f).get("dimensional_groups", [])
    bad = []
    for g in groups:
        if db.element(g["axis"]) is None:
            bad.append(g["axis"])
        bad += [m["element"] for m in g["fields"] if db.element(m["element"]) is None]
    if bad:
        raise LookupError(
            f"profile_fields.json names elements absent from taxonomy.db: "
            f"{sorted(set(bad))}")
    return groups


def load_textblock_bindings(path: str, db) -> list:
    """Load the report-source -> textblock-element bindings, failing closed if
    any element is absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        groups = json.load(f).get("textblocks", [])
    bad = [g["element"] for g in groups if db.element(g["element"]) is None]
    if bad:
        raise LookupError(
            f"profile_fields.json names textblock elements absent from "
            f"taxonomy.db: {sorted(set(bad))}")
    return groups


def report_textblocks(report_docx: dict, db, fields_path: str = DEFAULT_FIELDS) -> dict:
    """{element: HTML} — what each report would be filed as, read from this
    year's documents. The Disclosures screen shows it so the CS can correct
    it; generation uses the CS's version when there is one."""
    return {f.element: f.value for f in textblock_facts(report_docx, db, fields_path)}


def textblock_facts(report_docx: dict, db, fields_path: str = DEFAULT_FIELDS,
                    context_id: str = "D_CY", profile: dict = None) -> list:
    """Build textblock disclosure facts from report DOCX files. report_docx
    maps a source key (e.g. 'directors_report') to a .docx path; each bound
    element gets a fact whose value is the report's HTML (textBlockItemType is
    non-numeric, so no unit). Text is read deterministically (Guardrail 6).

    Each report is taken from where it actually starts (extraction.
    report_sections): an AGM notice before the board's report, or cover pages
    before the auditor's report, are not part of either. The report is looked
    for in its own slot first, then in the other upload (the two are often
    swapped or combined); only when neither holds its start is the whole
    document filed, as before."""
    from extraction.docx_text import extract_docx
    from extraction.report_sections import report_html
    facts = []
    paths = [p for p in (report_docx or {}).values() if p and os.path.exists(p)]
    edited = (profile or {}).get("disclosures") or {}
    for g in load_textblock_bindings(fields_path, db):
        own = report_docx.get(g["source"])
        if str(edited.get(g["element"]) or "").strip():
            continue              # the CS corrected it on Disclosures: that wins
        if not own or not os.path.exists(own):
            continue
        html = ""
        for path in [own] + [p for p in paths if p != own]:
            html = report_html(path, g["source"])
            if html:
                break
        if not html:
            html = extract_docx(own).to_html()
        if html:
            facts.append(Fact(element=g["element"], context_id=context_id,
                              value=html))
    return facts


def dimensional_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """Build dimensional contexts + facts for the directors, KMP, auditor,
    related-party, product and CSR groups, from the profile's lists. A group
    is typed (one context per entity, indexed 1..N) unless its config names
    explicit `members` — a table whose rows ARE fixed members of its axis
    (the CSR note's three earlier financial years). Returns (contexts, facts)."""
    period = ("duration", rp.cy_start, rp.cy_end)
    contexts, facts = [], []
    for g in load_dimensional_groups(fields_path, db):
        axis_qname = db.element(g["axis"])["qname"]   # resolve prefix from DB
        entities = profile.get(g["source"], [])
        if g.get("members"):
            contexts_facts = _member_rows(g, entities, db, axis_qname, period, profile)
            contexts += contexts_facts[0]
            facts += contexts_facts[1]
            continue
        # a table whose rows need a field (directors signing: a DIN) holds
        # only the entities that have it — a company secretary signs without
        # a DIN and is no row of a directors' signing table
        if g.get("require"):
            entities = [e for e in entities if str(e.get(g["require"]) or "").strip()]
        for i, entity in enumerate(entities, start=1):
            ctx = generate_typed_dim_contexts(
                db, axis_qname, "D_CY", period,
                profile.get("cin", ""), values=[str(i)])[0]
            entity_facts = [f for m in g["fields"]
                            if (f := _fact_for(m, entity.get(m["field"]), db,
                                               ctx.id)) is not None]
            if entity_facts:
                contexts.append(ctx)
                facts.extend(entity_facts)
    return contexts, facts


def _member_rows(g, entities, db, axis_qname, period, profile):
    """(contexts, facts) for a table whose rows are fixed members of its axis:
    row 1 is the first member, row 2 the second, and so on. A row the CS has
    not filled files nothing."""
    contexts, facts = [], []
    for member, entity in zip(g["members"], entities or []):
        e = db.element(member)
        if e is None:
            raise LookupError(f"{g['id']}: member {member!r} not in taxonomy.db")
        ctx = generate_explicit_dim_contexts(
            db, axis_qname, "D_CY", period, profile.get("cin", ""),
            members=[member])[0]
        row = [f for m in g["fields"]
               if (f := _fact_for(m, (entity or {}).get(m["field"]), db, ctx.id)) is not None]
        if row:
            contexts.append(ctx)
            facts.extend(row)
    return contexts, facts


def _without_defaults(db, members: dict) -> dict:
    """`members` with every axis dropped whose member is that axis's DEFAULT.

    A fact without an axis already means the axis's default member, so XBRL
    forbids writing it: MCA rejects the whole table when one appears ("the
    default member dimension … must never appear in the context", Syeds
    2024-25, where five borrowings were classified under the time-period
    domain head and took twelve more errors down with them). Dropping the
    axis keeps exactly the meaning the CS chose."""
    out = {}
    for axis, member in (members or {}).items():
        default = db.axis_default(split_qname(axis)[1])
        if default and split_qname(member)[1] == default:
            continue
        out[axis] = member
    return out


def classified_facts(classifications: list, db, rp, cin: str = "", issues: list = None):
    """Build multi-axis dimensional facts from CS-confirmed classifications.

    Each classification: {element, value, members: {axis_qname: member_qname}}
    and optionally py_value (the note's previous-year column) and rollup_axis.
    The fact lands in one context carrying an explicit member for every axis
    (e.g. a borrowing under time × classification × secured/unsecured).
    Lines confirmed into the SAME classification (element + member set) are
    one bucket: their values are summed into a single fact — e.g. two bank OD
    accounts both long-term / repayable-on-demand / secured file as their
    total, exactly as the accepted golden does. Monetary values are rounded to
    the filing's '000 after summing.

    rollup_axis + rollup_roles (set by the caller only when every line of the
    note is classified and they add up to the statement line): the bucket is
    also filed under each member ABOVE its member on that axis — in the
    hierarchy of the note's own role(s), never another note's — and once
    without that axis (the total of the other members); each the sum of the
    rounded buckets beneath it, as the accepted filings carry them. A member
    those role(s) put under more than one parent, or not at all, is filed on
    its own and in the total only, and `issues` is told.
    Returns (contexts, facts).
    """
    from engine.contexts import base_periods
    periods = base_periods(rp)
    base_for = {"instant": ("I_CY", "I_PY"), "duration": ("D_CY", "D_PY")}
    buckets = {}                         # (element, base, members) -> [e, sum, rollup axis]
    for c in classifications:
        e = db.element(c["element"])
        if e is None:
            raise LookupError(f"element {c['element']!r} not in taxonomy.db")
        members = tuple(_without_defaults(db, c.get("members", {})).items())
        years = [(base_for[e["period_type"]][0], c["value"])]
        if c.get("py_value") is not None:
            years.append((base_for[e["period_type"]][1], c["py_value"]))
        for base, val in years:
            cell = buckets.setdefault((c["element"], base, members), [e, None, None])
            if val is not None:
                cell[1] = Decimal(str(val)) + (Decimal(str(cell[1])) if cell[1] is not None else 0)
            cell[2] = cell[2] or (c.get("rollup_axis") and (c["rollup_axis"],
                                                            tuple(c.get("rollup_roles") or ())))
    filed = {}                           # (element, base, members) -> value, leaves first
    above, trees, odd = {}, {}, {}
    for (element, base, members), (e, val, axis) in buckets.items():
        if val is not None and e["data_type"] == "monetaryItemType":
            val = _round_thousands(val)
        filed[(element, base, members)] = val
        if not axis or val is None or axis[0] not in dict(members):
            continue
        axis, roles = axis
        if (axis, roles) not in trees:
            trees[(axis, roles)] = domain_parents(db, split_qname(axis)[1], roles)
        mine = split_qname(dict(members)[axis])[1]
        if unplaced_members([mine], trees[(axis, roles)]):
            odd[mine] = True
        ups = [tuple((ax, db.element(p)["qname"] if ax == axis else m) for ax, m in members)
               for p in _levels(mine, trees[(axis, roles)], True)[1:-1]]
        ups.append(tuple((ax, m) for ax, m in members if ax != axis))
        for up in ups:
            above[(element, base, up)] = above.get((element, base, up), 0) + Decimal(str(val))
    for key, v in above.items():
        filed[key] = v + (Decimal(str(filed[key])) if filed.get(key) is not None else 0)
    for m in odd:
        label = next((l["label"] for l in db.labels(m)
                      if l["role"] == "label" and l["lang"] == "en"), m).replace(" [Member]", "")
        if issues is not None:
            issues.append(("NOTE_CLASS_AMBIGUOUS",
                           f"“{label}” has no single place in this note's hierarchy in the "
                           f"taxonomy, so it is filed on its own and in the note's total, not "
                           f"under a class above it."))
    contexts, facts = {}, []
    for (element, base, members), val in filed.items():
        e = db.element(element)
        cid = "_".join([split_qname(m)[1] for _, m in members] + [base])
        if members and cid not in contexts:      # no member left: the plain period context
            contexts[cid] = Context(id=cid, entity_cin=cin, period=periods[base],
                                    dims=tuple(ExplicitDim(axis=ax, member=mem)
                                               for ax, mem in members))
        unit_id, decimals = derive_unit(e["data_type"])
        facts.append(Fact(element=element, context_id=cid,
                          value=str(val), unit_id=unit_id, decimals=decimals))
    return list(contexts.values()), facts


def load_explicit_schedules(path: str, db) -> list:
    """Load explicit-dimension schedule bindings, failing closed if any axis or
    bound element is absent from taxonomy.db, a "rollup" block names a field
    the schedule does not have, a bound role is not a role that carries the
    axis, or a member of the schedule's label binding ("class_members") is
    not a member of the axis in those role(s). (An entry's own member is
    data, validated at build time.)"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    schedules = data.get("explicit_schedules", [])
    bad = []
    for s in schedules:
        if db.element(s["axis"]) is None:
            bad.append(s["axis"])
        bad += [m["element"] for m in s["fields"] if db.element(m["element"]) is None]
    if bad:
        raise LookupError(
            f"profile_fields.json names elements absent from taxonomy.db: "
            f"{sorted(set(bad))}")
    for s in schedules:
        fields = {m["field"] for m in s["fields"]}
        stray = sorted({f for fs in s.get("rollup", {}).values() for f in fs} - fields)
        if stray:
            raise LookupError(f"explicit schedule {s['id']!r}: rollup names fields it "
                              f"does not have: {stray}")
        if "roles" in s or "rollup" in s or "class_members" in s:
            _check_members(db, f"explicit schedule {s['id']!r} class members", s["axis"],
                           s.get("roles"),
                           [m["member"] for m in data.get(s.get("class_members"), [])])
    return schedules


def _member_for(label: str, db, binding_key: str, fields_path: str):
    """Map a note label to its taxonomy member via a DB-validated binding."""
    with open(fields_path, encoding="utf-8") as f:
        rows = json.load(f).get(binding_key, [])
    bad = [m["member"] for m in rows if db.element(m["member"]) is None]
    if bad:
        raise LookupError(f"{binding_key} names absent elements: {bad}")
    by_label = {normalize_label(m["label"]): m["member"] for m in rows}
    return by_label.get(normalize_label(label))


def share_class_member(class_label: str, db, fields_path: str = DEFAULT_FIELDS):
    """'Equity shares' -> its share-capital-class member (or None)."""
    return _member_for(class_label, db, "share_class_members", fields_path)


def reserve_component_member(label: str, db, fields_path: str = DEFAULT_FIELDS):
    """'Surplus in the Statement of Profit and Loss' -> its reserve member."""
    return _member_for(label, db, "reserve_component_members", fields_path)


def inventory_class_member(label: str, db, fields_path: str = DEFAULT_FIELDS):
    """'Closing stock' -> its inventory-class member (or None)."""
    return _member_for(label, db, "inventory_class_members", fields_path)


def ppe_class_member(label: str, db, fields_path: str = DEFAULT_FIELDS):
    """'Plant & Machinery' -> its tangible-asset-class member (or None)."""
    return _member_for(label, db, "ppe_class_members", fields_path)


def domain_parents(db, axis: str, roles) -> tuple:
    """(parents, unplaced) for an axis's domain AS ONE NOTE'S ROLE(S) draw it
    — taxonomy.db's `dimensions` table keeps the role of every arc, and the
    same member sits under different parents in different notes (an
    inter-corporate deposit is a deposit in the borrowings note and a loan in
    the loans-and-advances one).

    parents = {member: its parent member}; None for a member directly under
    the domain's head, whose parent is the company total, filed WITHOUT the
    dimension. unplaced = members the role(s) put under more than one parent:
    nothing may be added up above them. Fails closed (LookupError) when a
    role is not in the taxonomy, does not give the axis exactly one domain
    head, or that head is not the axis's default member."""
    roles = list(roles or ())
    marks = ",".join("?" * len(roles))
    known = {r[0] for r in db.con.execute(f"SELECT uri FROM elrs WHERE uri IN ({marks})", roles)}
    if not roles or known != set(roles):
        raise LookupError(f"axis {axis!r}: roles absent from taxonomy.db: "
                          f"{sorted(set(roles) - known) or 'none bound'}")
    heads = {r[0] for r in db.con.execute(
        f"SELECT to_el FROM dimensions WHERE from_el=? AND arcrole='dimension-domain' "
        f"AND elr IN ({marks})", [axis] + roles)}
    default = {r[0] for r in db.con.execute(
        "SELECT to_el FROM dimensions WHERE from_el=? AND arcrole='dimension-default'", (axis,))}
    if len(heads) != 1 or heads != default:
        raise LookupError(f"axis {axis!r} has no single domain head that is its default "
                          f"member in {roles}: heads {sorted(heads)}, default {sorted(default)}")
    kids = {}
    for parent, kid in db.con.execute(
            f"SELECT DISTINCT from_el, to_el FROM dimensions WHERE arcrole='domain-member' "
            f"AND elr IN ({marks})", roles):
        kids.setdefault(parent, []).append(kid)
    head = next(iter(heads))
    parents, unplaced, frontier = {}, set(), [head]
    while frontier:
        cur = frontier.pop()
        for kid in kids.get(cur, ()):
            up = None if cur == head else cur
            if kid not in parents:
                parents[kid] = up
                frontier.append(kid)
            elif parents[kid] != up:
                unplaced.add(kid)
    return parents, unplaced


def _levels(member: str, tree: tuple, rollup: bool) -> list:
    """The member, then (when rolling up) each class above it in the note's
    hierarchy, then None for the company total. A member the hierarchy does
    not place under exactly one parent — itself, or anything above it — has
    no class above: only the company total."""
    out = [member]
    if rollup:
        parents, unplaced = tree
        chain = []
        while parents.get(([member] + chain)[-1]):
            chain.append(parents[([member] + chain)[-1]])
        if member in parents and not ({member} | set(chain)) & unplaced:
            out += chain
        out.append(None)
    return out


def unplaced_members(members, tree: tuple) -> list:
    """Of `members`, those with no single place in the note's hierarchy (see
    _levels) — the ones whose classes above are not filed."""
    parents, unplaced = tree
    out = []
    for m in members:
        chain = [m]
        while parents.get(chain[-1]):
            chain.append(parents[chain[-1]])
        if m not in parents or set(chain) & unplaced:
            out.append(m)
    return out


def _check_members(db, what: str, axis: str, roles, members):
    """Fail closed when a configured member is not a member of its axis in
    the note's role(s)."""
    parents, _ = domain_parents(db, axis, roles)
    bad = sorted(m for m in members if m not in parents)
    if bad:
        raise LookupError(f"{what}: not members of {axis} in {list(roles)}: {bad}")


def intangible_class_member(label: str, db, fields_path: str = DEFAULT_FIELDS):
    """'Computer Software' -> its intangible-asset-class member (or None)."""
    return _member_for(label, db, "intangible_class_members", fields_path)


def _ppe_cfg(db, fields_path: str = DEFAULT_FIELDS, schedule: str = "ppe_schedule") -> dict:
    """Load an asset schedule's axes/members/elements from profile_fields.json
    (Guardrail 2 — no XBRL names hardcoded in code), resolving each local name
    to its prefixed qname via taxonomy.db and failing closed on anything the
    taxonomy doesn't declare: a name that is not an element, a role that is
    not a role, a member (sub-class, gross, accumulated, or a bound class)
    that is not a member of its axis in the schedule's role(s)."""
    with open(fields_path, encoding="utf-8") as f:
        data = json.load(f)
    cfg = data.get(schedule)
    if not cfg:
        raise LookupError(f"profile_fields.json has no {schedule} binding")
    names = ([v for k, v in cfg.items() if isinstance(v, str) and k != "class_members"]
             + list(cfg.get("movement_elements", {}).values())
             + [n for ns in cfg.get("zero_grid", {}).values() for n in ns])
    bad = sorted(n for n in names if db.element(n) is None)
    if bad:
        raise LookupError(f"{schedule} names absent from taxonomy.db: {bad}")
    roles = cfg.get("roles")
    _check_members(db, f"{schedule} sub_member", cfg["sub_axis"], roles, [cfg["sub_member"]])
    _check_members(db, f"{schedule} gross / accumulated member", cfg["carry_axis"], roles,
                   [cfg["gross_member"], cfg["accumulated_member"]])
    _check_members(db, f"{schedule} class members", cfg["class_axis"], roles,
                   [m["member"] for m in data.get(cfg.get("class_members"), [])])
    q = lambda local: db.element(local)["qname"]
    return {
        "CLASS": q(cfg["class_axis"]), "SUB": q(cfg["sub_axis"]),
        "OWNED": q(cfg["sub_member"]), "CARRY": q(cfg["carry_axis"]),
        "GROSS": q(cfg["gross_member"]), "ACC": q(cfg["accumulated_member"]),
        "element": cfg["element"], "roles": roles,
        "movement": cfg.get("movement_elements", {}),
        "grid": {"GROSS": cfg.get("zero_grid", {}).get("gross", []),
                 "ACC": cfg.get("zero_grid", {}).get("accumulated", []),
                 None: cfg.get("zero_grid", {}).get("net", [])},
    }


def asset_schedule_facts(rows: list, db, rp, cin: str = "",
                         fields_path: str = DEFAULT_FIELDS,
                         schedule: str = "ppe_schedule", rollup: bool = False,
                         issues: list = None):
    """An asset schedule (fixed assets; intangible assets) as the accepted
    filings carry it. Per class, under class x sub-class (x gross /
    accumulated): the closing and opening balances, gross - accumulated as
    the net; the year's additions and disposals at gross, the charge at
    accumulated; at net the additions, the disposals NET of the depreciation
    written back on them, the charge (negative); and the class's total
    movement at each level.

    rows: [{member, label, gross, accumulated, gross_opening, additions,
    disposals, accumulated_opening, depreciation, accumulated_disposals}] in
    rupees, a class per workbook row. Everything is rounded to the filing's
    level first and every other figure is arithmetic on those rounded parts,
    so the rollups tie at the filing's precision.

    What is filed follows what the schedule's own figures PROVE, to the rupee:
      gross:        opening + additions - disposals = closing
      accumulated:  opening + charge - written back on disposals = closing
    Where a side holds, its closing balance is that same sum of rounded parts
    and its total movement is filed (at accumulated only when nothing was
    written back: the accepted filings show no element for that, so none is
    invented and a total that would not add up is left out). Where it does
    not hold (a revaluation or adjustment column this reader does not take)
    the closing is the figure as written and that side has no total movement.
    The NET level — additions, disposals, charge, total movement — is filed
    only when BOTH sides hold; otherwise none of it is filed for the class or
    for anything above it, and `issues` is told which class. A balance is
    filed even when nil; a movement only when it is not. An opening balance
    the schedule has no column for is not filed.

    rollup=True (the caller has shown the schedule is complete) adds every
    class ABOVE a filed class in the hierarchy of the schedule's own note
    role(s) — the sum of the classes filed under it — and the company totals
    (no class dimension; movements at net land in the plain period context).
    A class the role(s) put under more than one parent has no class above it
    (`issues` is told). The net company balance is the balance sheet's own
    line and is left to it. Returns (contexts, facts)."""
    import re
    c = _ppe_cfg(db, fields_path, schedule)
    mv, bal = c["movement"], c["element"]
    periods = {"I_CY": ("instant", rp.cy_end), "I_PY": ("instant", rp.py_end),
               "D_CY": ("duration", rp.cy_start, rp.cy_end)}
    tree = domain_parents(db, split_qname(c["CLASS"])[1], c["roles"])
    D0 = Decimal(0)
    cells, short = {}, set()         # (level, carry, base, element) -> figure
    grid_cells = set()               # (carry, element) MCA's table files even at 0
    issues = issues if issues is not None else []

    def put(ok, levels, carry, base, element, value):
        for lv in levels:
            if ok:
                cells[(lv, carry, base, element)] = cells.get((lv, carry, base, element), D0) + value
            else:                    # a class without it: nothing above can total it
                short.add((lv, carry, base, element))

    members = {}                     # member -> the workbook's own word for it
    for a in rows:
        me = db.element(split_qname(a["member"])[1])
        if me is None:
            raise LookupError(f"asset class member {a['member']!r} not in taxonomy.db")
        members.setdefault(me["name"], a.get("label") or me["name"])
        levels = _levels(me["name"], tree, rollup)
        raw = lambda k: Decimal(str(a.get(k) or 0))
        rnd = lambda k: None if a.get(k) is None else _round_thousands(a[k])
        go, ao = rnd("gross_opening"), rnd("accumulated_opening")
        add, disp, dep, back = (rnd(k) or D0 for k in (
            "additions", "disposals", "depreciation", "accumulated_disposals"))
        g_ties = go is not None and abs(
            raw("gross_opening") + raw("additions") - raw("disposals") - raw("gross")) <= 1
        a_ties = ao is not None and abs(
            raw("accumulated_opening") + raw("depreciation") - raw("accumulated_disposals")
            - raw("accumulated")) <= 1
        gc = go + add - disp if g_ties else _round_thousands(a["gross"])
        ac = ao + dep - back if a_ties else _round_thousands(a.get("accumulated") or 0)
        for base, g, acc in (("I_CY", gc, ac), ("I_PY", go, ao)):
            put(g is not None, levels, "GROSS", base, bal, g)
            put(acc is not None, levels, "ACC", base, bal, acc)
            put(g is not None and acc is not None, levels, None, base, bal,
                None if g is None or acc is None else g - acc)
        for key, v in (("additions", add), ("additions_total", add),
                       ("disposals", disp), ("disposals_others", disp)):
            if key in mv:
                put(True, levels, "GROSS", "D_CY", mv[key], v)
        if "depreciation" in mv:
            put(True, levels, "ACC", "D_CY", mv["depreciation"], dep)
        both = g_ties and a_ties
        for key, v in (("additions", add), ("additions_total", add),
                       ("disposals", disp - back),
                       ("disposals_others", disp - back), ("depreciation", -dep)):
            if key in mv:
                put(both, levels, None, "D_CY", mv[key], v)
        # every other movement MCA's table expects: the roll-forward proves it
        # nil (opening + the movements read = closing, on both sides), so
        # each is filed as 0 at the levels it belongs to. A class that does
        # not tie files none of them, and nothing above it does either.
        filed_here = {
            "GROSS": {mv.get(k) for k in ("additions", "additions_total", "disposals",
                                          "disposals_others", "changes")},
            "ACC": {mv.get(k) for k in ("depreciation", "changes")},
            None: {mv.get(k) for k in ("additions", "additions_total", "disposals",
                                       "disposals_others", "depreciation", "changes")},
        }
        written_back = {mv.get("disposals"), mv.get("disposals_others")}
        for carry, grid in c["grid"].items():
            ties = {"GROSS": g_ties, "ACC": a_ties, None: both}[carry]
            for element in grid:
                if element in filed_here[carry]:
                    continue             # filed above from the schedule's figure
                ok = ties and not (carry == "ACC" and back and element in written_back)
                put(ok, levels, carry, "D_CY", element, D0)
                grid_cells.add((carry, element))
        if "changes" in mv:
            put(g_ties, levels, "GROSS", "D_CY", mv["changes"], add - disp)
            put(a_ties and not back, levels, "ACC", "D_CY", mv["changes"], dep)
            put(both, levels, None, "D_CY", mv["changes"], add - disp + back - dep)
        if mv and not both and (add or disp or dep or back):
            issues.append(("NOTE_ROLLFORWARD",
                           f"Fixed-assets schedule, '{a.get('label') or me['name']}': opening + the "
                           f"year's movements is not the closing balance ("
                           + " and ".join(w for w, ok in (("cost", g_ties), ("depreciation", a_ties))
                                          if not ok)
                           + "), so its movement at net value is not filed — nor that of the "
                             "classes above it or of the company."))
    for m in (unplaced_members(members, tree) if rollup else ()):
        issues.append(("NOTE_CLASS_AMBIGUOUS",
                       f"Fixed-assets schedule: the taxonomy does not put '{members[m]}' "
                       f"under one class in this note, so no class above it is filed."))

    unit_id, decimals = derive_unit("monetaryItemType")
    sub_tag = re.sub(r"(Assets)?Member$", "", split_qname(c["OWNED"])[1])
    contexts, facts = {}, []
    # a movement the schedule read (additions, disposals, the charge, the
    # total change) is part of the grid too: filed even at 0 when the class
    # ties, as the accepted filings carry it
    for carry, grid in c["grid"].items():
        for element in grid:
            grid_cells.add((carry, element))
    for (lv, carry, base, element), v in cells.items():
        if (lv, carry, base, element) in short \
                or (element != bal and not v and (carry, element) not in grid_cells) \
                or (lv is None and carry is None and element == bal):
            continue
        dims = ((ExplicitDim(c["CLASS"], db.element(lv)["qname"]), ExplicitDim(c["SUB"], c["OWNED"]))
                if lv else ())
        if carry:
            dims += (ExplicitDim(c["CARRY"], c[carry]),)
        cid = "_".join(p for p in (lv or bal, sub_tag if lv else None,
                                   {"GROSS": "Gross", "ACC": "Acc"}.get(carry), base) if p) \
            if dims else base        # no dimension: the filing's own period context
        if dims and cid not in contexts:
            contexts[cid] = Context(id=cid, entity_cin=cin, period=periods[base], dims=dims)
        facts.append(Fact(element=element, context_id=cid, value=str(v),
                          unit_id=unit_id, decimals=decimals))
    return list(contexts.values()), facts


def _round_thousands(v):
    """Round a value to the FILING's monetary precision (engine/rounding.py).
    The name is historical: at the default level this is thousands, and a
    filing that declares Actual keeps its paise."""
    from engine.rounding import round_monetary
    return round_monetary(v)


def explicit_schedule_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """Build explicit-dimension note-schedule contexts + facts (e.g. share
    capital by class) from the profile's schedule lists. Each fact is routed to
    the instant or duration member context per the element's period type, so a
    schedule mixing both (ShareCapital instant + ParValuePerShare duration)
    lands in the right contexts. Member QNames come from taxonomy.db. An entry
    may carry the prior year's figures under "py" and a balance a year
    earlier still under "ppy" (instant only).

    Rollups: when EVERY entry of a schedule carries "rollup": true (the caller
    has shown the note is complete) and the binding has a "rollup" block, the
    fields it lists are also filed for each class above the entry's member in
    the hierarchy of the schedule's own note role(s) ("parents") and for the
    company total — the plain period context, no dimension ("total"). Each is
    the sum of the ROUNDED figures filed beneath it, and is filed only when
    every entry beneath it carries that figure for that period. A year's
    values may list under "no_rollup" the fields the note does not vouch for
    beyond the entry itself (another class has authorised capital; a count
    whose par is not known): those stay with the entry. A member the role(s)
    put under more than one parent has no class above it.
    Returns (contexts, facts)."""
    from engine.contexts import base_periods
    periods = base_periods(rp)
    years = (("cy", {"instant": "I_CY", "duration": "D_CY"}),
             ("py", {"instant": "I_PY", "duration": "D_PY"}),
             ("ppy", {"instant": "I_PPY"}))
    contexts, facts = {}, []
    for s in load_explicit_schedules(fields_path, db):
        axis_q = db.element(s["axis"])["qname"]
        entries = profile.get(s["source"], [])
        roll = s.get("rollup") if entries and all(e.get("rollup") for e in entries) else None
        tree = domain_parents(db, s["axis"], s.get("roles")) if roll else ({}, set())
        sums, under = {}, {}             # (level, base, field) -> [sum, entries]; level -> entries
        for entry in entries:
            member = entry.get(s.get("member_field", "member"))
            me = db.element(member)
            if me is None:
                raise LookupError(f"schedule member {member!r} not in taxonomy.db")
            above = _levels(member, tree, bool(roll))[1:]
            for lv in above:
                under[lv] = under.get(lv, 0) + 1
            for year, base_for in years:
                values = entry if year == "cy" else entry.get(year) or {}
                for m in s["fields"]:
                    e = db.element(m["element"])
                    base = base_for.get(e["period_type"])
                    val = values.get(m["field"])
                    if base is None or val is None:
                        continue
                    cid = f"{member}_{base}"
                    # note figures are full-rupee; the filing rounds money to '000
                    if e["data_type"] == "monetaryItemType":
                        val = _round_thousands(val)
                    f = _fact_for(m, val, db, cid)
                    if f is None:
                        continue
                    if cid not in contexts:
                        contexts[cid] = Context(
                            id=cid, entity_cin=profile.get("cin", ""),
                            period=periods[base],
                            dims=(ExplicitDim(axis=axis_q, member=me["qname"]),))
                    facts.append(f)
                    for lv in above:
                        if m["field"] in roll.get("parents" if lv else "total", ()) \
                                and m["field"] not in values.get("no_rollup", ()):
                            cell = sums.setdefault((lv, base, m["field"]), [Decimal(0), 0])
                            cell[0] += Decimal(str(val))
                            cell[1] += 1
        by_field = {m["field"]: m for m in s["fields"]}
        for (lv, base, field), (total, n) in sums.items():
            if n != under[lv]:
                continue                 # an entry beneath it lacks the figure
            cid = f"{lv}_{base}" if lv else base
            if lv and cid not in contexts:
                contexts[cid] = Context(
                    id=cid, entity_cin=profile.get("cin", ""), period=periods[base],
                    dims=(ExplicitDim(axis=axis_q, member=db.element(lv)["qname"]),))
            facts.append(_fact_for(by_field[field], total, db, cid))
    return list(contexts.values()), facts

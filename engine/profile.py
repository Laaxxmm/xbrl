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
from engine.contexts import generate_typed_dim_contexts, Context, ExplicitDim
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


def textblock_facts(report_docx: dict, db, fields_path: str = DEFAULT_FIELDS,
                    context_id: str = "D_CY") -> list:
    """Build textblock disclosure facts from report DOCX files. report_docx
    maps a source key (e.g. 'directors_report') to a .docx path; each bound
    element gets a fact whose value is the report's HTML (textBlockItemType is
    non-numeric, so no unit). Text is read deterministically (Guardrail 6)."""
    from extraction.docx_text import extract_docx
    facts = []
    for g in load_textblock_bindings(fields_path, db):
        path = report_docx.get(g["source"])
        if not path or not os.path.exists(path):
            continue
        html = extract_docx(path).to_html()
        if html:
            facts.append(Fact(element=g["element"], context_id=context_id,
                              value=html))
    return facts


def dimensional_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """Build typed-dimension contexts + facts for the directors, KMP and
    auditor groups (one typed context per entity, indexed 1..N), from the
    profile's `directors` / `auditors` lists. Returns (contexts, facts)."""
    period = ("duration", rp.cy_start, rp.cy_end)
    contexts, facts = [], []
    for g in load_dimensional_groups(fields_path, db):
        axis_qname = db.element(g["axis"])["qname"]   # resolve prefix from DB
        entities = profile.get(g["source"], [])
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


def classified_facts(classifications: list, db, rp, cin: str = ""):
    """Build multi-axis dimensional facts from CS-confirmed classifications.

    Each classification: {element, value, members: {axis_qname: member_qname}}.
    The fact lands in one context carrying an explicit member for every axis
    (e.g. a borrowing under time × classification × secured/unsecured).
    Lines confirmed into the SAME classification (element + member set) are
    one bucket: their values are summed into a single fact — e.g. two bank OD
    accounts both long-term / repayable-on-demand / secured file as their
    total, exactly as the accepted golden does. Monetary values are rounded to
    the filing's '000 after summing. Returns (contexts, facts).
    """
    base_for = {"instant": "I_CY", "duration": "D_CY"}
    period_for = {"instant": ("instant", rp.cy_end),
                  "duration": ("duration", rp.cy_start, rp.cy_end)}
    contexts, buckets = {}, {}
    for c in classifications:
        e = db.element(c["element"])
        if e is None:
            raise LookupError(f"element {c['element']!r} not in taxonomy.db")
        members = c.get("members", {})
        cid = "_".join(split_qname(m)[1] for m in members.values()) \
            + "_" + base_for[e["period_type"]]
        if cid not in contexts:
            dims = tuple(ExplicitDim(axis=ax, member=mem)
                         for ax, mem in members.items())
            contexts[cid] = Context(id=cid, entity_cin=cin,
                                    period=period_for[e["period_type"]], dims=dims)
        key = (c["element"], cid)
        val, prev = c["value"], buckets.get(key, (e, None))[1]
        if prev is not None:
            val = prev if val is None else Decimal(str(prev)) + Decimal(str(val))
        buckets[key] = (e, val)
    facts = []
    for (element, cid), (e, val) in buckets.items():
        if val is not None and e["data_type"] == "monetaryItemType":
            val = _round_thousands(val)
        unit_id, decimals = derive_unit(e["data_type"])
        facts.append(Fact(element=element, context_id=cid,
                          value=str(val), unit_id=unit_id, decimals=decimals))
    return list(contexts.values()), facts


def load_explicit_schedules(path: str, db) -> list:
    """Load explicit-dimension schedule bindings, failing closed if any axis or
    bound element is absent from taxonomy.db (members are data, validated at
    build time)."""
    with open(path, encoding="utf-8") as f:
        schedules = json.load(f).get("explicit_schedules", [])
    bad = []
    for s in schedules:
        if db.element(s["axis"]) is None:
            bad.append(s["axis"])
        bad += [m["element"] for m in s["fields"] if db.element(m["element"]) is None]
    if bad:
        raise LookupError(
            f"profile_fields.json names elements absent from taxonomy.db: "
            f"{sorted(set(bad))}")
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


def _ppe_cfg(db, fields_path: str = DEFAULT_FIELDS) -> dict:
    """Load the PPE schedule's axes/members/elements from profile_fields.json
    (Guardrail 2 — no XBRL names hardcoded in code), resolving each local name
    to its prefixed qname via taxonomy.db and failing closed on anything the
    taxonomy doesn't declare."""
    with open(fields_path, encoding="utf-8") as f:
        cfg = json.load(f).get("ppe_schedule")
    if not cfg:
        raise LookupError("profile_fields.json has no ppe_schedule binding")
    names = ([v for k, v in cfg.items() if isinstance(v, str)]
             + list(cfg.get("movement_elements", {}).values()))
    bad = sorted(n for n in names if db.element(n) is None)
    if bad:
        raise LookupError(f"ppe_schedule names absent from taxonomy.db: {bad}")
    q = lambda local: db.element(local)["qname"]
    return {
        "CLASS": q(cfg["class_axis"]), "SUB": q(cfg["sub_axis"]),
        "OWNED": q(cfg["owned_member"]), "CARRY": q(cfg["carry_axis"]),
        "GROSS": q(cfg["gross_member"]), "ACC": q(cfg["accumulated_member"]),
        "element": cfg["element"],
        "movement": cfg.get("movement_elements", {}),
    }


def ppe_facts(asset_classes: list, db, rp, cin: str = "",
              fields_path: str = DEFAULT_FIELDS):
    """Core PPE-by-class facts (instant): closing gross block, closing
    accumulated depreciation, and net (= gross - accumulated, both rounded to
    '000 so the carrying-amount rollup ties). Each under
    ClassesOfTangibleAssets × SubClasses(Owned) × CarryingAmount(Gross/Acc) —
    all names from the DB-validated ppe_schedule config. asset_classes:
    [{member (qname), gross, accumulated}]. Returns (contexts, facts).
    Movement detail is in ppe_movement_facts."""
    c = _ppe_cfg(db, fields_path)
    CLASS, SUB, OWNED = c["CLASS"], c["SUB"], c["OWNED"]
    CARRY, GROSS, ACC = c["CARRY"], c["GROSS"], c["ACC"]
    period = ("instant", rp.cy_end)
    unit_id, decimals = derive_unit("monetaryItemType")
    contexts, facts = {}, []

    def emit(cid, dims, value):
        if cid not in contexts:
            contexts[cid] = Context(id=cid, entity_cin=cin, period=period,
                                    dims=dims)
        facts.append(Fact(element=c["element"], context_id=cid,
                          value=str(value), unit_id=unit_id, decimals=decimals))

    for a in asset_classes:
        me = db.element(split_qname(a["member"])[1])
        if me is None:
            raise LookupError(f"PPE class member {a['member']!r} not in taxonomy.db")
        m = me["qname"]                            # resolve local -> prefixed qname
        ml = split_qname(m)[1]
        g = _round_thousands(a["gross"])
        acc = _round_thousands(a.get("accumulated") or 0)
        emit(f"{ml}_Owned_Gross_I_CY",
             (ExplicitDim(CLASS, m), ExplicitDim(SUB, OWNED), ExplicitDim(CARRY, GROSS)), g)
        emit(f"{ml}_Owned_Acc_I_CY",
             (ExplicitDim(CLASS, m), ExplicitDim(SUB, OWNED), ExplicitDim(CARRY, ACC)), acc)
        emit(f"{ml}_Owned_I_CY",
             (ExplicitDim(CLASS, m), ExplicitDim(SUB, OWNED)), g - acc)
    return list(contexts.values()), facts


def ppe_movement_facts(asset_classes: list, db, rp, cin: str = "",
                       fields_path: str = DEFAULT_FIELDS):
    """PPE movement detail per class (all '000-rounded so the rollup ties):
    opening gross/accumulated/net (prior-year-end instant) and the period's
    gross additions, gross disposals and depreciation charge (current-year
    duration), under ClassesOfTangibleAssets × SubClasses(Owned) ×
    CarryingAmount(Gross/Acc) — all names from the DB-validated ppe_schedule
    config. asset_classes: [{member, gross_opening, additions, disposals,
    accumulated_opening, depreciation}]. Movement components are emitted only
    when present and non-zero (an absent column is simply omitted). Returns
    (contexts, facts)."""
    c = _ppe_cfg(db, fields_path)
    CLASS, SUB, OWNED = c["CLASS"], c["SUB"], c["OWNED"]
    CARRY, GROSS, ACC = c["CARRY"], c["GROSS"], c["ACC"]
    opening = ("instant", rp.py_end)
    period = ("duration", rp.cy_start, rp.cy_end)
    unit_id, decimals = derive_unit("monetaryItemType")
    contexts, facts = {}, []

    def emit(cid, per, dims, element, value):
        if cid not in contexts:
            contexts[cid] = Context(id=cid, entity_cin=cin, period=per, dims=dims)
        facts.append(Fact(element=element, context_id=cid, value=str(value),
                          unit_id=unit_id, decimals=decimals))

    for a in asset_classes:
        me = db.element(split_qname(a["member"])[1])
        if me is None:
            raise LookupError(f"PPE class member {a['member']!r} not in taxonomy.db")
        m = me["qname"]
        ml = split_qname(m)[1]
        owned = (ExplicitDim(CLASS, m), ExplicitDim(SUB, OWNED))
        gdim = owned + (ExplicitDim(CARRY, GROSS),)
        adim = owned + (ExplicitDim(CARRY, ACC),)
        # opening balances (prior-year-end), rounded independently
        go = _round_thousands(a.get("gross_opening") or 0)
        ao = _round_thousands(a.get("accumulated_opening") or 0)
        emit(f"{ml}_Owned_Gross_I_PY", opening, gdim, c["element"], go)
        emit(f"{ml}_Owned_Acc_I_PY", opening, adim, c["element"], ao)
        emit(f"{ml}_Owned_I_PY", opening, owned, c["element"], go - ao)
        # period movements (current-year duration), only when present/non-zero
        add = _round_thousands(a.get("additions") or 0)
        if add:
            emit(f"{ml}_Owned_Gross_Add_D_CY", period, gdim,
                 c["movement"]["additions"], add)
        disp = _round_thousands(a.get("disposals") or 0)
        if disp:
            emit(f"{ml}_Owned_Gross_Disp_D_CY", period, gdim,
                 c["movement"]["disposals"], disp)
        dep = _round_thousands(a.get("depreciation") or 0)
        if dep:
            emit(f"{ml}_Owned_Acc_Dep_D_CY", period, adim,
                 c["movement"]["depreciation"], dep)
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
    earlier still under "ppy" (instant only). Returns (contexts, facts)."""
    from engine.contexts import base_periods
    periods = base_periods(rp)
    years = (("cy", {"instant": "I_CY", "duration": "D_CY"}),
             ("py", {"instant": "I_PY", "duration": "D_PY"}),
             ("ppy", {"instant": "I_PPY"}))
    contexts, facts = {}, []
    for s in load_explicit_schedules(fields_path, db):
        axis_q = db.element(s["axis"])["qname"]
        for entry in profile.get(s["source"], []):
            member = entry.get(s.get("member_field", "member"))
            me = db.element(member)
            if me is None:
                raise LookupError(f"schedule member {member!r} not in taxonomy.db")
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
    return list(contexts.values()), facts

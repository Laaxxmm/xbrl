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
        f = _fact_for(m, profile.get(m["field"]), db, context_id)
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
    element is absent from taxonomy.db."""
    with open(path, encoding="utf-8") as f:
        items = json.load(f).get("nilable_monetary", [])
    bad = sorted(m["element"] for m in items if db.element(m["element"]) is None)
    if bad:
        raise LookupError(
            f"profile_fields.json names nilable elements absent from "
            f"taxonomy.db: {bad}")
    return items


def nilable_monetary_facts(profile: dict, db, fields_path: str = DEFAULT_FIELDS) -> list:
    """Mandatory nil-able monetary disclosures (e.g. the investments note) that
    a complete filing must carry even when the company has none. Each emits its
    natural-period current- and prior-year facts, defaulting to 0 unless the
    client provides a value in profile['nil_values'][element] (in which case it
    is rounded to the filing's '000). Values are CS-overridable, not silently
    invented — Syed has no investments, so these are genuinely nil."""
    base = {"instant": ["I_CY", "I_PY"], "duration": ["D_CY", "D_PY"]}
    vals = (profile or {}).get("nil_values", {})
    unit_id, decimals = derive_unit("monetaryItemType")
    facts = []
    for m in load_nilable_bindings(fields_path, db):
        pt = db.element(m["element"])["period_type"]
        raw = vals.get(m["element"], 0)
        v = _round_thousands(raw) if raw else 0
        for ctx in base[pt]:
            facts.append(Fact(element=m["element"], context_id=ctx,
                              value=str(v), unit_id=unit_id, decimals=decimals))
    return facts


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
    profile's `directors` / `auditors` lists. Returns (contexts, facts).
    When a group mixes instant and duration elements, separate contexts are
    generated per period type so the period-type guard passes. Monetary
    values are rounded to the filing's '000."""
    periods = {
        "duration": ("duration", rp.cy_start, rp.cy_end),
        "instant": ("instant", rp.cy_end),
    }
    contexts, facts = [], []
    for g in load_dimensional_groups(fields_path, db):
        axis_qname = db.element(g["axis"])["qname"]
        entities = profile.get(g["source"], [])
        for i, entity in enumerate(entities, start=1):
            # Group fields by their element's period type
            by_period = {}
            for m in g["fields"]:
                e = db.element(m["element"])
                pt = e["period_type"]
                by_period.setdefault(pt, []).append(m)
            for pt, fields in by_period.items():
                per = periods[pt]
                suffix = "I_CY" if pt == "instant" else "D_CY"
                ctx = generate_typed_dim_contexts(
                    db, axis_qname, suffix, per,
                    profile.get("cin", ""), values=[str(i)])[0]
                entity_facts = []
                for m in fields:
                    val = entity.get(m["field"])
                    if val is None or val == "":
                        continue
                    e = db.element(m["element"])
                    unit_id, decimals = derive_unit(e["data_type"])
                    if e["data_type"] == "monetaryItemType":
                        val = _round_thousands(val)
                    entity_facts.append(Fact(
                        element=m["element"], context_id=ctx.id,
                        value=str(val), unit_id=unit_id, decimals=decimals))
                if entity_facts:
                    contexts.append(ctx)
                    facts.extend(entity_facts)
    return contexts, facts


def classified_facts(classifications: list, db, rp, cin: str = ""):
    """Build multi-axis dimensional facts from CS-confirmed classifications.

    Each classification: {element, value, members: {axis_qname: member_qname}}.
    The fact lands in one context carrying an explicit member for every axis
    (e.g. a borrowing under time × classification × secured/unsecured).
    Monetary values are rounded to the filing's '000. Returns (contexts, facts).
    """
    base_for = {"instant": "I_CY", "duration": "D_CY"}
    period_for = {"instant": ("instant", rp.cy_end),
                  "duration": ("duration", rp.cy_start, rp.cy_end)}
    contexts, facts = {}, []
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
        val = c["value"]
        if val is not None and e["data_type"] == "monetaryItemType":
            val = _round_thousands(val)
        unit_id, decimals = derive_unit(e["data_type"])
        facts.append(Fact(element=c["element"], context_id=cid,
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


def ppe_facts(asset_classes: list, db, rp, cin: str = ""):
    """Core PPE-by-class facts (instant): closing gross block, closing
    accumulated depreciation, and net (= gross - accumulated, both rounded to
    '000 so the carrying-amount rollup ties). Each under
    ClassesOfTangibleAssets × SubClasses(Owned) × CarryingAmount(Gross/Acc).
    asset_classes: [{member (qname), gross, accumulated}]. Returns (contexts,
    facts). Movement detail (opening + additions/disposals/depreciation) is in
    ppe_movement_facts."""
    CLASS = "in-gaap:ClassesOfTangibleAssetsAxis"
    SUB = "in-gaap:SubClassesOfTangibleAssetsAxis"
    OWNED = "in-gaap:OwnedAssetsMember"
    CARRY = "in-gaap:CarryingAmountAccumulatedDepreciationAndGrossCarryingAmountAxis"
    GROSS = "in-gaap:GrossCarryingAmountMember"
    ACC = "in-gaap:AccumulatedDepreciationAndImpairmentMember"
    period = ("instant", rp.cy_end)
    unit_id, decimals = derive_unit("monetaryItemType")
    contexts, facts = {}, []

    def emit(cid, dims, value):
        if cid not in contexts:
            contexts[cid] = Context(id=cid, entity_cin=cin, period=period,
                                    dims=dims)
        facts.append(Fact(element="TangibleAssets", context_id=cid,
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


def ppe_movement_facts(asset_classes: list, db, rp, cin: str = ""):
    """PPE movement detail per class (all '000-rounded so the rollup ties):
    opening gross/accumulated/net (prior-year-end instant) and the period's
    gross additions, gross disposals and depreciation charge (current-year
    duration), under ClassesOfTangibleAssets × SubClasses(Owned) ×
    CarryingAmount(Gross/Acc). asset_classes: [{member, gross_opening,
    additions, disposals, accumulated_opening, depreciation}]. Movement
    components are emitted only when present and non-zero (an absent column is
    simply omitted). Returns (contexts, facts)."""
    CLASS = "in-gaap:ClassesOfTangibleAssetsAxis"
    SUB = "in-gaap:SubClassesOfTangibleAssetsAxis"
    OWNED = "in-gaap:OwnedAssetsMember"
    CARRY = "in-gaap:CarryingAmountAccumulatedDepreciationAndGrossCarryingAmountAxis"
    GROSS = "in-gaap:GrossCarryingAmountMember"
    ACC = "in-gaap:AccumulatedDepreciationAndImpairmentMember"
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
        emit(f"{ml}_Owned_Gross_I_PY", opening, gdim, "TangibleAssets", go)
        emit(f"{ml}_Owned_Acc_I_PY", opening, adim, "TangibleAssets", ao)
        emit(f"{ml}_Owned_I_PY", opening, owned, "TangibleAssets", go - ao)
        # period movements (current-year duration), only when present/non-zero
        add = _round_thousands(a.get("additions") or 0)
        if add:
            emit(f"{ml}_Owned_Gross_Add_D_CY", period, gdim,
                 "AdditionsOtherThanThroughBusinessCombinationsTangibleAssets", add)
        disp = _round_thousands(a.get("disposals") or 0)
        if disp:
            emit(f"{ml}_Owned_Gross_Disp_D_CY", period, gdim,
                 "DisposalsTangibleAssets", disp)
        dep = _round_thousands(a.get("depreciation") or 0)
        if dep:
            emit(f"{ml}_Owned_Acc_Dep_D_CY", period, adim,
                 "DepreciationTangibleAssets", dep)
    return list(contexts.values()), facts


def _round_thousands(v):
    """Round a value to the nearest 1000 (the filing's 'Thousands' rounding)."""
    return int((Decimal(v) / 1000).quantize(Decimal(1), ROUND_HALF_UP)) * 1000


def explicit_schedule_facts(profile: dict, db, rp, fields_path: str = DEFAULT_FIELDS):
    """Build explicit-dimension note-schedule contexts + facts (e.g. share
    capital by class) from the profile's schedule lists. Each fact is routed to
    the instant or duration member context per the element's period type, so a
    schedule mixing both (ShareCapital instant + ParValuePerShare duration)
    lands in the right contexts. Member QNames come from taxonomy.db. Returns
    (contexts, facts)."""
    base_for = {"instant": "I_CY", "duration": "D_CY"}
    period_for = {"instant": ("instant", rp.cy_end),
                  "duration": ("duration", rp.cy_start, rp.cy_end)}
    contexts, facts = {}, []
    for s in load_explicit_schedules(fields_path, db):
        axis_q = db.element(s["axis"])["qname"]
        for entry in profile.get(s["source"], []):
            member = entry.get(s.get("member_field", "member"))
            me = db.element(member)
            if me is None:
                raise LookupError(f"schedule member {member!r} not in taxonomy.db")
            for m in s["fields"]:
                e = db.element(m["element"])
                cid = f"{member}_{base_for[e['period_type']]}"
                val = entry.get(m["field"])
                # note figures are full-rupee; the filing rounds money to '000
                if val is not None and e["data_type"] == "monetaryItemType":
                    val = _round_thousands(val)
                f = _fact_for(m, val, db, cid)
                if f is None:
                    continue
                if cid not in contexts:
                    contexts[cid] = Context(
                        id=cid, entity_cin=profile.get("cin", ""),
                        period=period_for[e["period_type"]],
                        dims=(ExplicitDim(axis=axis_q, member=me["qname"]),))
                facts.append(f)
    return list(contexts.values()), facts


def eps_facts(profile: dict, db, xlsx_path: str = None) -> list:
    """Earnings per share: basic and diluted. Values come from profile or
    extraction from the workbook. Emits under D_CY (duration). If a value is
    not available, the fact is emitted as nil."""
    facts = []
    vals = (profile or {}).get("eps", {})
    basic = vals.get("basic")
    diluted = vals.get("diluted")
    # Extract from workbook if not in profile
    if basic is None and xlsx_path:
        from extraction.notes import extract_eps as _extract_eps
        eps_note = _extract_eps(xlsx_path)
        if eps_note:
            basic = eps_note.basic
            diluted = eps_note.diluted
    for local_name, val in [("BasicEarningPerEquityShare", basic),
                             ("DilutedEarningsPerEquityShare", diluted)]:
        e = db.element(local_name)
        if e is None:
            continue
        unit_id, decimals = derive_unit(e["data_type"])
        if val is not None:
            facts.append(Fact(element=local_name, context_id="D_CY",
                              value=str(val), unit_id=unit_id, decimals=decimals))
        else:
            facts.append(Fact(element=local_name, context_id="D_CY",
                              is_nil=True))
    return facts


def related_party_transaction_facts(profile: dict, db, rp,
                                     fields_path: str = DEFAULT_FIELDS):
    """Related-party transaction amounts: for each transaction in
    profile['related_party_transactions'], emit the appropriate element
    under CategoriesOfRelatedPartiesAxis (typed dimension with party name).
    The element is chosen based on the transaction nature; if none matches,
    it falls back to the generic purchase/sale/service elements.
    Returns (contexts, facts)."""
    from engine.contexts import TypedDim
    txns = (profile or {}).get("related_party_transactions", [])
    if not txns:
        return [], []
    # Element lookup from taxonomy DB: map nature keywords to elements
    nature_map = [
        ("purchase", "PurchasesOfGoodsRelatedPartyTransactions"),
        ("sale", "RevenueFromSaleOfGoodsRelatedPartyTransactions"),
        ("service receiv", "ServicesReceivedRelatedPartyTransactions"),
        ("service rend", "RevenueFromRenderingOfServicesRelatedPartyTransactions"),
        ("lease lessor", "LeasesAsLessorRelatedPartyTransactions"),
        ("lease lessee", "LeasesAsLesseeRelatedPartyTransactions"),
        ("advance given", "AdvancesGivenDuringYearRelatedPartyTransactions"),
        ("advance taken", "AdvancesTakenDuringYearRelatedPartyTransactions"),
        ("interest paid", "InterestPaidDuringYearRelatedPartyTransactions"),
        ("interest received", "InterestReceivedDuringYearRelatedPartyTransactions"),
    ]
    # Validate the nature_map elements exist in DB
    valid_map = []
    for kw, el_name in nature_map:
        if db.element(el_name) is not None:
            valid_map.append((kw, el_name))
    axis_local = "CategoriesOfRelatedPartiesAxis"
    axis_e = db.element(axis_local)
    if axis_e is None:
        raise LookupError(f"axis {axis_local!r} not in taxonomy.db")
    domain_local = axis_e.get("typed_domain_ref")
    if not domain_local:
        raise LookupError(f"axis {axis_local!r} has no typed_domain_ref")
    domain = db.typed_domain(domain_local)
    if domain is None:
        raise LookupError(f"typed domain {domain_local!r} not in taxonomy.db")
    period = ("duration", rp.cy_start, rp.cy_end)
    unit_id, decimals = derive_unit("monetaryItemType")
    contexts, facts = {}, []
    for i, txn in enumerate(txns, start=1):
        party_name = txn.get("party_name", "")
        nature = (txn.get("nature") or "").lower()
        amount_cy = txn.get("amount_cy")
        amount_py = txn.get("amount_py")
        if amount_cy is None and amount_py is None:
            continue
        # Find the best matching element for this transaction nature
        el_name = "OtherRelatedPartyTransactionsExpense"
        if db.element(el_name) is None:
            el_name = None
        for kw, candidate in valid_map:
            if kw in nature:
                el_name = candidate
                break
        if el_name is None:
            continue
        # Build typed context for this party
        cid = f"RPT_{domain_local}_{axis_local}_{party_name.replace(' ', '')}_D_CY"
        if cid not in contexts:
            contexts[cid] = Context(
                id=cid, entity_cin=profile.get("cin", ""),
                period=period,
                dims=(TypedDim(axis=axis_e["qname"], domain=domain["qname"],
                                value=party_name),))
        if amount_cy is not None:
            v = _round_thousands(amount_cy)
            facts.append(Fact(element=el_name, context_id=cid,
                              value=str(v), unit_id=unit_id, decimals=decimals))
    return list(contexts.values()), facts


def movement_facts(profile: dict, db, rp, xlsx_path: str = None,
                   fields_path: str = DEFAULT_FIELDS):
    """Prior-year (I_PPY) movement comparatives for PPE, share capital,
    reserves. Emits opening balance facts at I_PPY context when the data
    is available in extracted notes. Controlled by
    profile['emit_fy2_movements'] (defaults to false from profile_fields)."""
    with open(fields_path, encoding="utf-8") as f:
        flags = json.load(f).get("flags", {})
    if not flags.get("emit_fy2_movements", False):
        return [], []
    period = ("instant", rp.ppy_end)
    unit_id, decimals = derive_unit("monetaryItemType")
    contexts, facts = {}, []
    ppy_ctx = None

    def _emit(cid, element, value, dims=()):
        nonlocal ppy_ctx
        if cid not in contexts:
            contexts[cid] = Context(
                id=cid, entity_cin=profile.get("cin", ""),
                period=period, dims=dims)
        facts.append(Fact(element=element, context_id=cid,
                          value=str(value), unit_id=unit_id, decimals=decimals))

    # PPE opening balances (prior-prior year-end)
    if xlsx_path:
        from extraction.notes import extract_ppe_schedule
        from engine.namespaces import split_qname
        CLASS = "in-gaap:ClassesOfTangibleAssetsAxis"
        SUB = "in-gaap:SubClassesOfTangibleAssetsAxis"
        OWNED = "in-gaap:OwnedAssetsMember"
        for a in extract_ppe_schedule(xlsx_path):
            if a.gross_opening is None:
                continue
            label = a.label
            member_name = ppe_class_member(label, db)
            if not member_name:
                continue
            me = db.element(member_name)
            if me is None:
                continue
            ml = split_qname(me["qname"])[1]
            g = _round_thousands(a.gross_opening)
            acc = _round_thousands(a.accumulated_opening or 0)
            owned_dims = (ExplicitDim(CLASS, me["qname"]),
                          ExplicitDim(SUB, OWNED))
            _emit(f"{ml}_Owned_Gross_I_PPY", "TangibleAssets", g, owned_dims)
            _emit(f"{ml}_Owned_Acc_I_PPY", "TangibleAssets", acc, owned_dims)
            _emit(f"{ml}_Owned_I_PPY", "TangibleAssets", g - acc, owned_dims)
    return list(contexts.values()), facts

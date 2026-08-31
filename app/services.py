"""
Wizard pipeline orchestration — ties the real Phase 1-5 components together:

  extraction (Phase 4) -> matcher (Phase 2) -> review rows
  confirm -> per-client mapping memory + audit log (Guardrail 8)
  generate -> engine (Phase 3) -> validators (Phase 5)

No numbers pass through the LLM (rule 5): extraction is deterministic;
the matcher only proposes element NAMES for human confirmation.
"""

import os
import json
from dataclasses import dataclass, field, asdict
from decimal import Decimal
from typing import List, Optional

from datetime import date

from extraction.excel import extract_statements, detect_scale_hint  # noqa: F401
from extraction.excel_v2 import extract_with_report  # noqa: F401
from matcher.match import Matcher
from matcher.classify import Classifier
from matcher.memory import ClientMemory
from engine.load import parse_instance
from engine.instance import InstanceBuilder
from engine.facts import Fact, standard_units, derive_unit
from engine.contexts import ReportingPeriod, generate_base_contexts
from validators import validate_all

# statement display order for the review screen
SECTION_ORDER = {"BS": 0, "PL": 1, "CFS": 2}
SECTION_TITLE = {"BS": "Balance Sheet", "PL": "Statement of Profit & Loss",
                 "CFS": "Cash Flow Statement"}


@dataclass
class ReviewRow:
    label: str                       # as it reads in the accounts
    section: str
    cy_value: Optional[Decimal]
    py_value: Optional[Decimal]
    source: str                      # e.g. "BS!E13"
    proposed_element: Optional[str]
    confidence: str                  # green | amber | red
    reasons: List[str] = field(default_factory=list)
    candidates: List[dict] = field(default_factory=list)  # {element,label}
    note_ref: Optional[str] = None
    prompt_hash: Optional[str] = None
    model: Optional[str] = None
    hint: str = ""                   # plain-English guidance for the CS
    is_unlabelled: bool = False      # subtotal/blank-label row
    from_memory: bool = False        # mapping carried from a prior filing


def _hint(level, classify_status, reasons, has_label, from_memory=False) -> str:
    """Turn internal confidence reasons into one plain-English sentence."""
    if not has_label:
        return "No line-item name was found here — this is usually a subtotal. Map it only if you need to."
    if from_memory:
        return "Reused from this client's last filing — confirm it still applies, or re-pick if the accounts changed."
    if classify_status == "no_candidates":
        return "No match found — type in the box to search, then pick the right element."
    if level == "green":
        return ""
    joined = " ".join(reasons)
    if level == "amber":
        if "period mismatch" in joined:
            return "This element doesn't fit this statement's period — please check."
        if "gap" in joined:
            return "A few similar elements scored close — confirm this is the right one."
        if "balance" in joined:
            return "The debit/credit side looks unusual for this element — double-check."
        if "differs from last year" in joined:
            return "This differs from last year's mapping — confirm the change is intended."
        return "Please review and confirm."
    # red
    if "period mismatch" in joined:
        return "The best match doesn't fit this statement's period — you must choose the right element."
    return "You must choose the correct element before generating."


def make_matcher(db, memory=None) -> Matcher:
    """Real LLM matcher when ANTHROPIC_API_KEY is set; otherwise a
    deterministic retrieval-only matcher (propose retrieval #1) so the wizard
    and Loop D run offline. Confidence is computed identically either way."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return Matcher(db, memory=memory)
    top1 = Classifier(decide_fn=lambda prompt: '{"choice": 0}')
    return Matcher(db, classifier=top1, memory=memory)


def _src(ref) -> str:
    if ref is None:
        return ""
    if ref.cell:
        return f"{ref.sheet}!{ref.cell}"
    if ref.page:
        return f"p.{ref.page}"
    return ref.document


def process_filing(xlsx_path: str, db, memory=None, matcher=None,
                 corrections: dict = None) -> List[ReviewRow]:
    """Extract primary statements and propose an element for each valued line
    item. Returns review rows ordered by statement.
    B7: accepts optional corrections dict to override extracted values."""
    matcher = matcher or make_matcher(db, memory)
    result = extract_statements(xlsx_path)
    # B7: Apply corrections (keyed by "sheet:row_num:cy_value" / "...py_value")
    if corrections:
        for li in result.line_items:
            if li.row is None:
                continue
            cy_key = f"{li.section}:{li.row}:cy_value"
            py_key = f"{li.section}:{li.row}:py_value"
            if cy_key in corrections:
                li.cy_value = parse_decimal(corrections[cy_key])
            if py_key in corrections:
                li.py_value = parse_decimal(corrections[py_key])
    rows = []
    for li in result.with_values():
        has_label = bool(li.label and li.label.strip())
        m = matcher.match(li.label) if has_label else None
        status = m.classify.status if (m and m.classify) else "no_candidates"
        level = m.confidence.level if m else "red"
        reasons = m.confidence.reasons if m else []
        from_memory = bool(m and m.source == "memory")
        cands = m.candidates[:8] if m else []
        # a memory hit short-circuits retrieval (candidates=[]); still populate
        # the dropdown so the CS can re-pick this year if the accounts changed
        if from_memory and not cands and has_label:
            cands = matcher.retriever.retrieve(li.label, limit=8)
        rows.append(ReviewRow(
            label=li.label.strip() if has_label
                  else f"(unnamed total · {li.section} row {li.row})",
            section=li.section,
            cy_value=li.cy_value, py_value=li.py_value,
            source=_src(li.cy_source or li.py_source),
            proposed_element=m.element if m else None,
            confidence=level, reasons=reasons,
            candidates=[{"element": c.element, "label": c.standard_label}
                        for c in cands],
            note_ref=li.note_ref,
            prompt_hash=m.provenance.get("prompt_hash") if m else None,
            model=m.provenance.get("model") if m else None,
            hint=_hint(level, status, reasons, has_label, from_memory),
            is_unlabelled=not has_label, from_memory=from_memory))
    rows.sort(key=lambda r: (SECTION_ORDER.get(r.section, 99), r.label))
    return rows


def load_classification_notes(db):
    """Notes whose dimensional classification the CS confirms, from
    data/profile_fields.json — DB-validated (element + each axis)."""
    from engine.profile import DEFAULT_FIELDS
    with open(DEFAULT_FIELDS, encoding="utf-8") as f:
        notes = json.load(f).get("classification_notes", [])
    for n in notes:
        if db.element(n["element"]) is None:
            raise LookupError(f"classification note element absent: {n['element']}")
        for ax in n["axes"]:
            if db.element(ax["qname"].split(":")[-1]) is None:
                raise LookupError(f"classification axis absent: {ax['qname']}")
    return notes


def classify_lines(xlsx_path: str, db, memory) -> list:
    """For the classify screen: each note's value lines with, per axis, a
    proposed member (matcher-assisted) + the full constrained option list and
    the current confirmation."""
    from extraction.notes import extract_note_lines
    from matcher.members import propose_members, axis_member_options
    out = []
    for note in load_classification_notes(db):
        rows = []
        for line in extract_note_lines(xlsx_path, note["note_title"]):
            rec = memory.classification_lookup(line.label) if memory else None
            axes = []
            for ax in note["axes"]:
                proposed = propose_members(db, ax["qname"], line.label, limit=1)
                top = proposed[0]["member"] if proposed else None
                selected = (rec["members"].get(ax["qname"]) if rec else None) or top
                axes.append({"qname": ax["qname"], "label": ax["label"],
                             "options": axis_member_options(db, ax["qname"]),
                             "selected": selected})
            rows.append({"label": line.label, "value": str(line.value),
                         "source": f"{line.source.sheet}!{line.source.cell}",
                         "element": note["element"],
                         "confirmed": rec is not None, "axes": axes})
        out.append({"id": note["id"], "title": note["note_title"], "rows": rows})
    return out


def confirm_classification(memory, label, element, members, *, confirmed_by,
                           app_con=None, cin=None, fy=None):
    rec = memory.confirm_classification(label, element, members,
                                        confirmed_by=confirmed_by)
    if app_con is not None:
        from app import db as appdb
        appdb.log_audit(app_con, cin, fy, "classify", label=label,
                        element=element, confirmed_by=confirmed_by)
    return rec


def bulk_confirm_section(memory, rows: list, section: str, *, confirmed_by,
                         app_con=None, cin=None, fy=None) -> int:
    """Confirm every proposed mapping in a statement section in one action
    (saves the CS clicking each row). Skips rows with no proposed element."""
    n = 0
    for r in rows:
        if r.get("section") != section:
            continue
        element = r.get("confirmed_element") or r.get("proposed_element")
        if not element or memory.db.element(element) is None:
            continue
        confirm_mapping(memory, r["label"], element, confirmed_by=confirmed_by,
                        source="matcher", confidence=r.get("confidence"),
                        app_con=app_con, cin=cin, fy=fy)
        n += 1
    return n


def confirm_mapping(memory: ClientMemory, label: str, element: str, *,
                    confirmed_by: str, source: str = "manual",
                    confidence: str = None, model: str = None,
                    prompt_hash: str = None, app_con=None, cin=None, fy=None):
    """Persist a confirmed mapping (memory) and record it in the audit log."""
    rec = memory.confirm(label, element, source=source, confidence=confidence,
                         model=model, prompt_hash=prompt_hash,
                         confirmed_by=confirmed_by)
    if app_con is not None:
        from app import db as appdb
        appdb.log_audit(app_con, cin, fy, "confirm", label=label,
                        element=element, source=source, confidence=confidence,
                        model=model, prompt_hash=prompt_hash,
                        confirmed_by=confirmed_by)
    return rec


def save_review_state(filing_dir: str, rows: list):
    """Atomically write review.json with the current state of review rows.
    Uses the same os.replace pattern as ClientMemory for crash safety."""
    import tempfile
    path = os.path.join(filing_dir, "review.json")
    os.makedirs(filing_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=filing_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def generate_from_instance(xml_path: str, db) -> dict:
    """Round-trip path (also used to regenerate from last year's XML): parse a
    complete instance, re-emit through the DB-verified engine, and validate."""
    cin, contexts, units, facts = parse_instance(xml_path)
    builder = InstanceBuilder(db)
    xml = builder.to_bytes(cin, contexts, units, facts)
    report = validate_all(facts, contexts, db)
    return {"cin": cin, "xml": xml, "report": report,
            "fact_count": len(facts), "context_count": len(contexts)}


def rows_to_dicts(rows: List[ReviewRow]) -> list:
    """JSON-serializable review rows (Decimals -> str) for caching/render."""
    out = []
    for r in rows:
        d = asdict(r)
        d["cy_value"] = str(r.cy_value) if r.cy_value is not None else None
        d["py_value"] = str(r.py_value) if r.py_value is not None else None
        out.append(d)
    return out


def note_schedule_summary(xlsx_path: str, db) -> List[dict]:
    """Read-only view of the note schedules the generator picks up from the
    Note BS / Note PL sheets, so the CS can see what was captured (and how each
    class maps to a taxonomy member) before generating. Figures are shown as
    extracted; rounding to the filing's '000 happens at generation. Robust to a
    workbook that lacks any given note."""
    from extraction.notes import (extract_share_capital, extract_reserves,
                                   extract_inventories, extract_ppe_schedule)
    from engine.profile import (share_class_member, reserve_component_member,
                                 inventory_class_member, ppe_class_member)

    def _src(s):
        return f"{s.sheet}!{s.cell}" if s and s.cell else (s.sheet if s else "")

    def _try(fn):
        try:
            return fn()
        except Exception:
            return None

    sections = []
    n = _try(lambda: extract_share_capital(xlsx_path))
    if n:
        m = share_class_member(n.class_label, db)
        sections.append({"title": "Share capital", "member_axis": "share class",
            "rows": [
                {"label": f"{n.class_label} — issued capital",
                 "value": str(n.issued_value), "source": _src(n.source), "member": m},
                {"label": f"{n.class_label} — authorised capital",
                 "value": str(n.authorised_value), "source": _src(n.source), "member": m},
            ]})
    n = _try(lambda: extract_reserves(xlsx_path))
    if n:
        m = reserve_component_member(n.component_label, db)
        sections.append({"title": "Reserves & surplus", "member_axis": "reserve component",
            "rows": [
                {"label": f"{n.component_label} — closing", "value": str(n.closing),
                 "source": _src(n.source), "member": m},
                {"label": f"{n.component_label} — profit for the year",
                 "value": str(n.profit), "source": _src(n.source), "member": m},
            ]})
    n = _try(lambda: extract_inventories(xlsx_path))
    if n:
        m = inventory_class_member(n.component_label, db)
        sections.append({"title": "Inventories", "member_axis": "inventory class",
            "rows": [{"label": n.component_label, "value": str(n.value),
                      "source": _src(n.source), "member": m}]})
    ppe = _try(lambda: extract_ppe_schedule(xlsx_path)) or []
    if ppe:
        rows = []
        for a in ppe:
            rows.append({"label": a.label,
                         "value": f"gross {a.gross_closing} · acc. dep. {a.accumulated_closing}",
                         "source": _src(a.source), "member": ppe_class_member(a.label, db)})
        sections.append({"title": "Property, plant & equipment (by class)",
                         "member_axis": "asset class", "rows": rows})
    from extraction.notes_pnl import (extract_other_expenses,
                                       extract_employee_benefit_expense,
                                       extract_cost_of_materials)
    for title, fn in [("Other expenses", extract_other_expenses),
                       ("Employee benefit expense", extract_employee_benefit_expense),
                       ("Cost of materials consumed", extract_cost_of_materials)]:
        n = _try(lambda f=fn: f(xlsx_path))
        if n and n.lines:
            sections.append({"title": title, "member_axis": "",
                "rows": [{"label": l.label, "value": str(l.value),
                          "source": _src(l.source)} for l in n.lines]})
    return sections


def search_elements(db, query: str, limit: int = 8) -> List[dict]:
    """Constrained free-text search over taxonomy.db so the CS can find the
    right element when the proposed dropdown is wrong (a red row would
    otherwise be a dead end). Every result is a real element; the confirm
    route re-validates the chosen name against the DB (Guardrail 3 — the human
    picks from the taxonomy, no name is ever free-generated)."""
    if not query or len(query.strip()) < 2:
        return []
    out, seen = [], set()
    for r in db.search(query.strip(), limit=limit * 3):
        name = (r.get("element_name") or "").split(" ", 1)[0]
        if not name or name in seen or db.element(name) is None:
            continue
        seen.add(name)
        out.append({"element": name, "label": r.get("standard_label") or name})
        if len(out) >= limit:
            break
    return out


def reporting_period_from_fy(fy: str) -> ReportingPeriod:
    """'2024-25' -> Indian FY periods (Apr 1 .. Mar 31)."""
    start_year = int(fy.split("-")[0])
    cy_start, cy_end = date(start_year, 4, 1), date(start_year + 1, 3, 31)
    py_start, py_end = date(start_year - 1, 4, 1), date(start_year, 3, 31)
    ppy_end = date(start_year - 1, 3, 31)
    return ReportingPeriod(cy_start, cy_end, py_start, py_end, ppy_end)


def generate_from_confirmed(xlsx_path: str, fy: str, cin: str, memory, db,
                            report_docx: dict = None) -> dict:
    """Forward path: build an instance from the CONFIRMED (label -> element)
    mappings + extracted values, then validate. Only confirmed primary line
    items become facts (fail closed — Guardrail 7: unmapped items are not
    emitted), so the validator report typically still flags missing mandatory
    company-identity facts until the rest of the filing is captured. Returns
    the emitted XML, the report, and the count of unmapped valued rows."""
    rp = reporting_period_from_fy(fy)
    contexts = generate_base_contexts(rp, cin)
    units = standard_units()
    facts, unmapped = [], 0

    from engine.profile import (company_facts, dimensional_facts,
                                 explicit_schedule_facts, shareholder_facts,
                                 caro_disclosure_facts, trade_receivables_facts,
                                 share_class_member,
                                 reserve_component_member, inventory_class_member)
    from extraction.notes import (extract_share_capital, extract_reserves,
                                  extract_inventories)

    # client profile (company master + directors/auditor); may be absent
    prof_path = os.path.join(memory.dir, "profile.json")
    profile = {}
    if os.path.exists(prof_path):
        with open(prof_path, encoding="utf-8") as f:
            profile = json.load(f)
    profile.setdefault("cin", cin)
    profile.setdefault("reporting_start_date", rp.cy_start.isoformat())
    profile.setdefault("reporting_end_date", rp.cy_end.isoformat())

    # share-capital schedule sourced from the workbook's note (overrides any
    # placeholder in profile.json) — real figures, with their source cell
    scn = extract_share_capital(xlsx_path)
    if scn is not None:
        member = share_class_member(scn.class_label, db)
        if member:
            profile["share_capital_classes"] = [scn.as_schedule_entry(member)]

    # reserves-and-surplus schedule from the note (Surplus component movement)
    rsv = extract_reserves(xlsx_path)
    if rsv is not None:
        member = reserve_component_member(rsv.component_label, db)
        if member:
            profile["reserves_components"] = [rsv.as_schedule_entry(member)]

    # inventories schedule from the note (stock-in-trade class)
    inv = extract_inventories(xlsx_path)
    if inv is not None:
        member = inventory_class_member(inv.component_label, db)
        if member:
            profile["inventories_classes"] = [inv.as_schedule_entry(member)]

    # PPE-by-class breakdown + movement from the fixed-assets schedule
    from engine.profile import ppe_class_member, ppe_facts, ppe_movement_facts
    from extraction.notes import extract_ppe_schedule
    ppe_classes, ppe_moves = [], []
    for a in extract_ppe_schedule(xlsx_path):
        member = ppe_class_member(a.label, db)
        if member:
            ppe_classes.append({"member": member, "gross": a.gross_closing,
                                "accumulated": a.accumulated_closing})
            ppe_moves.append({"member": member, "gross_opening": a.gross_opening,
                              "additions": a.additions, "disposals": a.disposals,
                              "accumulated_opening": a.accumulated_opening,
                              "depreciation": a.depreciation})
    if ppe_classes:
        for gen, arg in ((ppe_facts, ppe_classes), (ppe_movement_facts, ppe_moves)):
            gctx, gfacts = gen(arg, db, rp, cin)
            contexts.extend(gctx)
            facts.extend(gfacts)

    # multi-axis classifications the CS confirmed (borrowings etc.)
    from engine.profile import classified_facts
    from extraction.notes import extract_note_lines
    classifications = []
    for note in load_classification_notes(db):
        for line in extract_note_lines(xlsx_path, note["note_title"]):
            rec = memory.classification_lookup(line.label)
            if rec:
                classifications.append({"element": rec["element"],
                                        "value": line.value,
                                        "members": rec["members"]})
    if classifications:
        cctx, cfacts = classified_facts(classifications, db, rp, cin)
        contexts.extend(cctx)
        facts.extend(cfacts)

    facts.extend(company_facts(profile, db))
    # entity-level disclosure tail (CARO/CSR/related-party booleans, enums,
    # narrative + board-meeting-date disclosures) from profile['disclosures']
    from engine.profile import (disclosure_facts, nilable_monetary_facts,
                                 note_textblock_facts)
    facts.extend(disclosure_facts(profile, db))
    # mandatory nil-able monetary disclosures (e.g. investments note)
    facts.extend(nilable_monetary_facts(profile, db))
    # note explanatory textblocks (accounting policies, EPS, tax, …)
    facts.extend(note_textblock_facts(profile, db))
    for gen in (dimensional_facts, explicit_schedule_facts, shareholder_facts,
                caro_disclosure_facts, trade_receivables_facts):
        gctx, gfacts = gen(profile, db, rp)
        contexts.extend(gctx)
        facts.extend(gfacts)

    # D4: related-party transaction amounts
    from engine.profile import (related_party_transaction_facts, eps_facts,
                                 movement_facts)
    gctx, gfacts = related_party_transaction_facts(profile, db, rp)
    contexts.extend(gctx)
    facts.extend(gfacts)

    # D5: EPS facts
    facts.extend(eps_facts(profile, db, xlsx_path))

    # D8: movement facts (I_PPY, only when flag is true)
    gctx, gfacts = movement_facts(profile, db, rp, xlsx_path)
    contexts.extend(gctx)
    facts.extend(gfacts)

    # narrative disclosures from the auditor/director report DOCX
    if report_docx:
        from engine.profile import textblock_facts
        facts.extend(textblock_facts(report_docx, db))

    from engine.profile import _round_thousands
    result = extract_statements(xlsx_path)
    for li in result.with_values():
        element = memory.element_for(li.label)
        if element is None:
            unmapped += 1
            continue
        e = db.element(element)
        if e is None:
            continue
        instant = e["period_type"] == "instant"
        unit_id, decimals = derive_unit(e["data_type"])
        monetary = e["data_type"] == "monetaryItemType"

        def _v(value):
            # full-rupee figures filed in '000 (LevelOfRounding=Thousands), so
            # primaries round consistently with the note schedules -> a uniform
            # filing whose calc rollups still tie at the filing's precision
            return str(_round_thousands(value) if monetary else value)

        if li.cy_value is not None:
            facts.append(Fact(element=element,
                              context_id="I_CY" if instant else "D_CY",
                              value=_v(li.cy_value), unit_id=unit_id,
                              decimals=decimals))
        if li.py_value is not None:
            facts.append(Fact(element=element,
                              context_id="I_PY" if instant else "D_PY",
                              value=_v(li.py_value), unit_id=unit_id,
                              decimals=decimals))
    builder = InstanceBuilder(db)
    xml = builder.to_bytes(cin, contexts, units, facts)
    report = validate_all(facts, contexts, db)
    return {"cin": cin, "xml": xml, "report": report,
            "fact_count": len(facts), "unmapped": unmapped}


def preview_html(rows: List[ReviewRow]) -> str:
    """Minimal human-readable preview of the proposed mappings, grouped by
    statement (WeasyPrint renders this to PDF when available)."""
    parts = ["<html><head><meta charset='utf-8'><style>"
             "table{border-collapse:collapse;width:100%}"
             "td,th{border:1px solid #ccc;padding:4px;font:13px sans-serif}"
             "h2{font:600 16px sans-serif}</style></head><body>"]
    by_section = {}
    for r in rows:
        by_section.setdefault(r.section, []).append(r)
    for section in sorted(by_section, key=lambda s: SECTION_ORDER.get(s, 99)):
        parts.append(f"<h2>{SECTION_TITLE.get(section, section)}</h2><table>")
        parts.append("<tr><th>Line item</th><th>Element</th>"
                     "<th>Current year</th><th>Previous year</th></tr>")
        for r in by_section[section]:
            parts.append(
                f"<tr><td>{r.label}</td><td>{r.proposed_element or ''}</td>"
                f"<td>{r.cy_value if r.cy_value is not None else ''}</td>"
                f"<td>{r.py_value if r.py_value is not None else ''}</td></tr>")
        parts.append("</table>")
    parts.append("</body></html>")
    return "".join(parts)


def extract_for_preview(xlsx_path: str) -> dict:
    """Run extract_with_report() and return the full extraction report for
    the preview screen (B7). Also loads any previously saved overrides."""
    report = extract_with_report(xlsx_path)
    # load previously saved overrides (if any)
    override_path = xlsx_path + ".overrides.json"
    overrides = {}
    if os.path.exists(override_path):
        with open(override_path, encoding="utf-8") as f:
            overrides = json.load(f)
    report["overrides"] = overrides
    return report


def apply_overrides(report_rows: list, overrides: dict) -> list:
    """Apply CS overrides (keyed by "sheet:row_num") to report rows.
    Returns the updated rows list."""
    for row in report_rows:
        key = f"{row['sheet']}:{row['row_num']}"
        if key in overrides:
            ov = overrides[key]
            if "cy_value" in ov:
                row["cy_value"] = ov["cy_value"]
            if "py_value" in ov:
                row["py_value"] = ov["py_value"]
            row["_overridden"] = True
    return report_rows


# ---- C1: risk-prioritized review ordering -------------------------------
def sort_review_rows(rows: list) -> list:
    """Order rows for review: RED first, then AMBER, then GREEN.
    Within each group: sort by section (BS < PL < CFS), unlabelled last.
    Greens from_memory go to the very bottom."""
    CONF_ORDER = {"red": 0, "amber": 1, "green": 2}

    def _key(r):
        conf = CONF_ORDER.get(r.get("confidence", "amber"), 1)
        # from_memory greens go to the very bottom (after all other greens)
        if conf == 2 and r.get("from_memory"):
            conf = 3
        sec = SECTION_ORDER.get(r.get("section", ""), 99)
        unlabelled = 1 if r.get("is_unlabelled") else 0
        return (conf, sec, unlabelled)

    return sorted(rows, key=_key)


def value_sanity_checks(rows: list) -> list:
    """C3: Value sanity checks. Returns a list of
    {label, check_type, message} dicts for flagged rows.
    Works on row dicts (as stored in review.json)."""
    ZERO_ON_UNUSUAL_KEYWORDS = [
        'revenue', 'share capital', 'equity', 'borrowing',
        'trade payable', 'trade receivable', 'cash', 'tax',
    ]
    checks = []
    for r in rows:
        label_lower = (r.get("label") or "").lower()
        cy_val = r.get("cy_value")
        py_val = r.get("py_value")
        cy = _to_float(cy_val)
        py = _to_float(py_val)

        # ZERO_ON_UNUSUAL: flag if value is 0 AND label matches keywords
        if cy == 0 and any(kw in label_lower for kw in ZERO_ON_UNUSUAL_KEYWORDS):
            checks.append({
                "label": r["label"],
                "check_type": "ZERO_ON_UNUSUAL",
                "message": f"Value is zero for '{r['label']}' — confirm this is correct",
            })

        # NEGATIVE_ON_POSITIVE_BALANCE: flag if cy < 0 AND balance is 'debit'
        # (negative on a debit-balance item is suspicious)
        if cy is not None and cy < 0:
            proposed = r.get("proposed_element") or r.get("confirmed_element")
            # We check if we can determine balance from the row's candidates
            # Since we don't have the db here, we check candidates if available
            for c in (r.get("candidates") or []):
                if c.get("element") == proposed and c.get("balance") == "debit":
                    checks.append({
                        "label": r["label"],
                        "check_type": "NEGATIVE_ON_POSITIVE_BALANCE",
                        "message": f"Negative value on a debit-balance item — double-check sign",
                    })
                    break

        # YOY_SWING: abs(cy/py - 1) > 10 (i.e. >1000% change)
        if (cy is not None and py is not None
                and py != 0 and cy != 0):
            ratio = abs(cy / py - 1)
            if ratio > 10:
                multiplier = abs(cy / py)
                checks.append({
                    "label": r["label"],
                    "check_type": "YOY_SWING",
                    "message": (f"₹{py:,.0f} last year, ₹{cy:,.0f} this year — "
                                f"{multiplier:.1f}x change, confirm this is correct"),
                })

        # MAGNITUDE_ODDITY: check if cy_value has >3 significant digits
        # different from the section norm
        # Group values by section and compute the median order of magnitude
    # Do magnitude check as a second pass
    by_section = {}
    for r in rows:
        sec = r.get("section", "")
        cy = _to_float(r.get("cy_value"))
        if cy is not None and cy != 0:
            by_section.setdefault(sec, []).append(abs(cy))
    section_norms = {}
    for sec, vals in by_section.items():
        if not vals:
            continue
        # Use median order of magnitude as the section norm
        orders = [int(_sig_figs(v)) for v in vals]
        orders.sort()
        section_norms[sec] = orders[len(orders) // 2]

    for r in rows:
        cy = _to_float(r.get("cy_value"))
        if cy is None or cy == 0:
            continue
        sec = r.get("section", "")
        norm = section_norms.get(sec)
        if norm is None:
            continue
        my_order = _sig_figs(cy)
        if abs(my_order - norm) > 3:
            checks.append({
                "label": r["label"],
                "check_type": "MAGNITUDE_ODDITY",
                "message": (f"₹{cy:,.0f} is {'much larger' if my_order > norm else 'much smaller'} "
                            f"than other items in this section — check scale"),
            })

    return checks


def _sig_figs(value):
    """Return the number of digits in the integer part (order of magnitude)."""
    if value == 0:
        return 0
    import math
    return math.floor(math.log10(abs(value))) + 1


def _to_float(val):
    """Try to convert a value to float. Returns None if not possible."""
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def sanity_checks(rows: list) -> list:
    """C3: Value sanity checks. Appends flags to each row dict."""
    RARELY_ZERO = {
        "revenuefromoperations", "revenue", "totalrevenue", "sharecapital",
        "equitysharecapital", "totalassets", "totalassetslesstotalliabilities",
    }
    RARELY_NEGATIVE = {
        "revenuefromoperations", "revenue", "totalrevenue",
        "sharecapital", "equitysharecapital", "grossblock",
        "propertyplantandequipment", "inventories",
    }
    flags = []
    for r in rows:
        row_flags = []
        label_norm = (r.get("label") or "").lower().replace(" ", "").replace("_", "")
        cy = r.get("cy_value")
        py = r.get("py_value")
        cy_num = None
        py_num = None
        try:
            cy_num = float(cy) if cy is not None else None
        except (ValueError, TypeError):
            pass
        try:
            py_num = float(py) if py is not None else None
        except (ValueError, TypeError):
            pass

        # Check for unusually zero values
        if cy_num == 0 or py_num == 0:
            proposed_norm = (r.get("proposed_element") or "").lower().replace(":", "")
            if proposed_norm in RARELY_ZERO:
                row_flags.append("⚠ Unusually zero")

        # Check for large CY vs PY swing >10x
        if (cy_num is not None and py_num is not None
                and py_num != 0 and cy_num != 0):
            ratio = abs(cy_num / py_num)
            if ratio > 10:
                row_flags.append(
                    f"⚠ Large year-over-year change (₹{py_num:,.0f} → ₹{cy_num:,.0f})")

        # Check for negative values on items rarely negative
        if (cy_num is not None and cy_num < 0) or (py_num is not None and py_num < 0):
            proposed_norm = (r.get("proposed_element") or "").lower().replace(":", "")
            if proposed_norm in RARELY_NEGATIVE:
                row_flags.append("⚠ Unusually negative")

        r["sanity_flags"] = row_flags
        flags.extend(row_flags)
    return rows

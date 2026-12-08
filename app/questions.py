"""
Every doubt the tool still has about a filing, as ONE short list of questions
for the CS (the Questions page). Pure functions over the existing services —
no Flask, no model calls, and no business logic of their own: each question
names the existing service call that answering it makes (app/routes_questions).

A question is a dict:
    id        unique on the page (a mapping question's is its Review row id)
    kind      total | decision | missing | agreed | mapping | carried | reading
    group     the heading it is shown under
    question  one plain sentence — taxonomy labels, never element names
    detail    figures, source cell, why the tool is unsure
    answer    {"type": "choice" | "yesno" | "tick" | "text", "options": [...]}
    action    what answering does
    blocking  True when Generate refuses until it is answered
plus the fields its answer form posts (label, section, element, keys…).
"""

import re
from itertools import groupby

from app import services
from engine.rounding import rounding_level
from validators.util import to_decimal

NOT_FILED = "__not_filed__"          # the dropdown's "leave this line out"
# kinds Generate refuses on; details carried from last year only await a tick
BLOCKING = frozenset({"total", "decision", "missing", "agreed", "mapping"})
CHECKS = ("total", "decision")       # kinds that need the workbook re-read


def _q(qid, kind, group, question, detail, answer_type, options=(), action="", **fields):
    return {"id": qid, "kind": kind, "group": group, "question": question,
            "detail": detail, "action": action, "blocking": kind in BLOCKING,
            "answer": {"type": answer_type, "options": list(options)}, **fields}


def _amount(v) -> str:
    d = to_decimal(v)
    if d is None:
        return ""
    return f"{d:,.0f}" if d == d.to_integral_value() else f"{d:,.2f}"


def _plural(n, word) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---- statement lines ---------------------------------------------------
def overlay(rows, memory) -> list:
    """Review rows with the CS's decisions so far laid over them (what the
    Review screen does on load), each with its Review row id."""
    seen = {}
    for r in rows:
        seen[r["section"]] = seen.get(r["section"], 0) + 1
        r["rid"] = f"st-{r['section']}-{seen[r['section']]}"
        r["confirmed_element"] = memory.element_for(r["label"], r["section"])
        r["excluded"] = memory.is_excluded(r["label"], r["section"])
    return rows


def _settled(r) -> bool:
    return bool(r.get("confirmed_element") or r.get("excluded"))


def _to_file(r) -> bool:
    """A labelled line carrying a figure — Generate refuses while one is
    neither confirmed nor marked not filed."""
    return bool(r["label"].strip() and not r.get("is_unlabelled") and any(
        to_decimal(v) for v in (r.get("cy_value"), r.get("py_value"))))


def green_pending(rows, section=None) -> list:
    """Green proposals (two independent sources agree) not yet confirmed —
    the only rows a "confirm all" may touch."""
    return [r for r in rows if r.get("confidence") == "green" and not _settled(r)
            and r.get("proposed_element") and section in (None, r["section"])]


def open_statements(rows) -> set:
    """Statements that still have a line to settle (their totals are not
    calculated until every line is)."""
    return {r["section"] for r in rows if _to_file(r) and not _settled(r)}


def _said_by(src, element) -> list:
    who = []
    if element in src.get("last_year", ()):
        who.append("last year's filing")
    if src.get("ai") == element:
        who.append("AI")
    twin = src.get("twin") or {}
    if twin.get("element") == element:
        who.append(f"your {twin['nature']} filing")
    firm = src.get("firm") or {}
    if firm.get("element") == element:
        who.append(_plural(firm.get("clients", 0), "other client"))
    if src.get("search") == element:
        who.append("search")
    return who


def _in_words(text, labels: dict) -> str:
    """The tool's reasons name elements; show their taxonomy labels."""
    for name in sorted(labels, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(name)}\b", labels[name], text)
    return text


def _mapping_question(r, db) -> dict:
    src = r.get("sources") or {}
    proposal = r.get("proposed_element")
    cands = [c for c in r.get("candidates") or []          # rows saved before the filter
             if services.element_fits_row(db, c["element"], r["section"], r.get("side")) is None]
    if proposal and proposal not in {c["element"] for c in cands}:
        cands.insert(0, {"element": proposal, "label": services._std_label(db, proposal)})
    labels = {c["element"]: c.get("label") or c["element"] for c in cands}
    for e in [src.get("ai"), (src.get("twin") or {}).get("element"),
              (src.get("firm") or {}).get("element")]:
        if e and e not in labels and db.element(e) is not None:
            labels[e] = services._std_label(db, e)
    options = [{"value": c["element"], "element": c["element"],
                "label": labels[c["element"]], "said_by": _said_by(src, c["element"]),
                "selected": c["element"] == proposal} for c in cands]
    options.append({"value": NOT_FILED, "element": None, "said_by": [], "selected": False,
                    "label": "Not filed — leave this line out of the filing"})
    figures = " · ".join(f"{year} {_amount(r.get(key))}" for key, year in
                         (("cy_value", "This year"), ("py_value", "Last year"))
                         if to_decimal(r.get(key)))
    why = r.get("hint") or "; ".join(r.get("reasons") or [])
    title = services.section_title(r["section"], db)
    q = _q(r["rid"], "mapping", title,
           f"Which line of the MCA form should “{r['label']}” be filed under?",
           " ".join(x for x in (f"{figures} — from {r['source']}." if r.get("source")
                                else figures, _in_words(why, labels)) if x),
           "choice", options,
           action="confirms the line under the chosen element, or marks it not filed",
           label=r["label"], section=r["section"], confidence=r.get("confidence"),
           proposed=proposal)
    if r.get("note"):                # a note's line: Generate does not wait for it —
        q["blocking"] = False        # an unsettled note is simply not broken down
        q["question"] = (f"Which part of “{r['note']['of']}” is “{r['label']}” "
                         f"(note “{r['note']['title']}”)?")
    return q


def mapping_questions(rows, db) -> list:
    """Per statement, in workbook order: one line to confirm every green
    proposal at once, then a question for each line with a figure that is
    not green and neither confirmed nor marked not filed. `rows` = overlay()."""
    out = []
    for section, grp in groupby(rows, key=lambda r: r["section"]):
        grp = list(grp)
        title = services.section_title(section, db)
        greens = green_pending(grp)
        if greens:
            n = len(greens)
            out.append(_q(
                f"green-{section}", "agreed", title,
                f"{_plural(n, 'line')} agreed by two sources — confirm "
                f"{'them all' if n != 1 else 'it'}?",
                "For each, two independent sources name the same MCA line (last "
                "year's accepted filing, the AI, other clients' filings, the "
                "statement's own arithmetic) and nothing speaks against it.",
                "tick", action="confirms every green line of this statement",
                section=section, count=n))
        out += [_mapping_question(r, db) for r in grp
                if _to_file(r) and not _settled(r) and r.get("confidence") != "green"]
    return out


def lines_needing_nothing(rows) -> int:
    """Lines the CS has nothing to do for: settled already, or not filed
    (no caption or no figure). `rows` = overlay()."""
    pending = {id(r) for r in green_pending(rows)}
    return sum(1 for r in rows if id(r) not in pending and not (
        _to_file(r) and not _settled(r) and r.get("confidence") != "green"))


# ---- totals the workbook doesn't print ---------------------------------
def total_questions(rows, memory, db, xlsx, overrides, fy=None) -> list:
    """Required totals calculated from the confirmed lines, awaiting the CS's
    yes for their current value — the Review screen's "derived" card."""
    if not xlsx or not any(r.get("confirmed_element") for r in rows):
        return []
    with rounding_level(services.filing_rounding_level(memory, fy)):
        filed = services.confirmed_line_values(xlsx, db, memory, overrides)
        derived = services.derive_totals(filed, db, services._required_numeric(
            db, open_statements(rows)))
    out = []
    for d in derived:
        if memory.derived_confirmed(d["element"], services.derived_values_key(d["values"])):
            continue
        cy, py = (next((d["values"][c] for c in ctxs if c in d["values"]), None)
                  for ctxs in (("I_CY", "D_CY"), ("I_PY", "D_PY")))
        parts = d["parts"].get("I_CY", d["parts"].get("D_CY", []))
        detail = "Added from: " + " + ".join(
            f"{services._std_label(db, c)} {_amount(v)}" for c, v in parts) + "."
        if py is not None:
            detail += f" Last year it comes to {_amount(py)}."
        if memory.derived_confirmed(d["element"]):
            detail += " It has changed since you last confirmed it."
        out.append(_q(
            f"total-{d['element']}", "total", "Totals the workbook doesn't print",
            f"The workbook has no line for “{d['label']}”. File it as "
            f"{_amount(cy)}, the sum of the lines you confirmed?",
            detail, "yesno",
            [{"value": "yes", "label": "Yes, file it"},
             {"value": "no", "label": "No — check the lines on Review"}],
            action="confirms the calculated total for exactly this value",
            element=d["element"], label=d["label"]))
    return out


# ---- decisions the Generate screen offers ------------------------------
def run_checks(cin, fy, *, memory, db, xlsx, overrides=None, last_year_xml=None,
               report_docx=None, note_lines=None) -> dict:
    """Build and validate the filing exactly as Generate does (nothing is
    written) — the only way to learn its one-click decisions. Deterministic,
    no model call; a few seconds on a real workbook. note_lines: the layout
    read's proven note lines, as Generate is given them."""
    return services.generate_from_confirmed(
        xlsx, fy, cin, memory, db, report_docx=report_docx, overrides=overrides,
        last_year_xml=last_year_xml, **({"note_lines": note_lines} if note_lines else {}))


def decision_questions(generated, asked=()) -> list:
    """The errors Generate would let the CS settle in one click, then what it
    offers from last year's filing (app.skeleton — optional, and not asked
    again once the CS said no to that list). `asked` = elements already put
    as a calculated-total question."""
    out = []
    for i, d in enumerate((generated or {}).get("decisions", [])):
        if (d["kind"] == "derived" and d["element"] in asked) or d.get("declined"):
            continue
        form = {k: d[k] for k in ("kind", "element", "label", "section", "exclude", "key",
                                  "count") if k in d}
        if d.get("optional"):
            q = _q(f"decide-{i}", "decision", "From last year's filing — figures and zeros",
                   d["title"], d["detail"], "yesno",
                   [{"value": "yes", "label": d["button"]},
                    {"value": "no", "label": "No — leave them out"}],
                   action="adds exactly the listed facts and rebuilds the filing; "
                          "\"no\" leaves them out", form=form, optional=True,
                   count=d["count"], rows=d["rows"])
            # blocking only when a yes was given for a list that has since
            # changed: those figures are no longer filed until it is answered
            q["blocking"] = bool(d.get("changed"))
            out.append(q)
            continue
        out.append(_q(
            f"decide-{i}", "decision", "Totals that don't add up yet",
            d["title"] + " — fix it this way?", d["detail"], "yesno",
            [{"value": "yes", "label": d["button"]},
             {"value": "no", "label": "No — I'll fix it on Review"}],
            action="takes the decision exactly as the Generate screen does, "
                   "and rebuilds the filing", form=form))
    return out


# ---- details Generate refuses without ----------------------------------
def missing_questions(db, profile) -> list:
    """Company details every filing must carry that are still blank; each
    links to its own field on the Company details page (not re-built here).
    A name offered from the Start screen but never saved still counts."""
    identity, _sections = services.company_fields(db, profile or {})
    return [_q(f"missing-{f['field']}", "missing", "Company details still needed",
               f"“{f['label']}” is required in every filing and is still blank.",
               "Fill it in on Company details — it is kept for this client's "
               "next filing too.", "text",
               action="opens the field on the Company details page",
               endpoint="wizard.company", anchor=f"f-{f['field']}", label=f["label"])
            for f in identity
            if f["required"] and not f["fixed"] and f["value"] in (None, "")]


# ---- details carried forward from last year's filing -------------------
def carried_pending(memory, db, last_year_xml, fy, documents=None) -> list:
    """services.carry_forward_pending, or nothing while it doesn't exist."""
    fn = getattr(services, "carry_forward_pending", None)
    more = {"documents": documents} if documents else {}     # only when something was read
    return list(fn(memory, db, last_year_xml, fy=fy, **more) or []) if fn else []


def carried_questions(memory, db, last_year_xml, fy, documents=None) -> list:
    """One question per detail that was read: standing details of last
    year's filing (the filing for the year before `fy` — any other year
    offers nothing) and what this year's reports say (`documents`), each
    naming its source. A whole row (a director, an auditor…) is one detail.
    Tick = accept it into the profile; "Not this year" = stop offering it.
    individual: it is ticked on its own, never with its group.
    version: what the answer posts back with the key — the answer is refused
    when the detail is no longer the one shown (services.offer_version)."""
    out, items, order = [], carried_pending(memory, db, last_year_xml, fy, documents), {}
    for item in items:                       # keep each group's details together
        order.setdefault(item["group"], len(order))
    for n, item in enumerate(sorted(items, key=lambda i: order[i["group"]])):
        version = services.offer_version([item])
        item = {"source": "last year's filing", "flag": None, "individual": False, **item}
        last = item["source"] == "last year's filing"
        out.append(_q(
            f"carried-{n}", "carried",
            ("From last year's filing — " if last and not documents else "Read for you — ")
            + str(item["group"]).replace("_", " "),
            f"Is this {'still ' if last else ''}right? {item['label']}: {item['value']}",
            f"Read from {item['source']}."
            + (f" Careful: {item['flag']}." if item["flag"] else "")
            + " Nothing is filed from it until you "
            "tick it here, or type or copy it in on its own page and save.", "tick",
            action="a tick accepts the detail into this filing; \"Not this year\" "
                   "stops offering it",
            keys=[item["key"]], row=item.get("row"), individual=item["individual"],
            version=version))
    return out


# ---- how the workbook was read (the layout read's proof) ---------------
READING_GROUP = "How the workbook was read"
_STATEMENTS = tuple(services.SECTION_ORDER)
_READERS = ("RULE_READER_DIFFERS", "RULE_READER_ONLY", "LAYOUT_READER_ONLY")
# findings the CS can act on (extraction.layout.verify); the rest are for the record
_READING_CODES = frozenset(_READERS) | {
    "UNREAD_FIGURE", "FIGURE_OUTSIDE_RANGE", "UNNAMED_COLUMN", "TOTAL_NOT_PROVEN",
    "NOTE_TOTAL_MISMATCH", "BS_SIDES_DIFFER", "NOTE_NOT_TIED", "RULE_READER_OTHER_SHEET",
    "STATEMENT_YEAR_DIFFERS"}
_READING_SHEETS = frozenset({"RULE_READER_OTHER_SHEET", "STATEMENT_YEAR_DIFFERS"})
_READING_MANY = 3                    # more of one kind on one statement: one question
_FILED = "The figure filed is the standard (rule-based) reader's."
_SHEET_FILED = "The statement is filed from the sheet chosen on the Sheets step."
_NOTE_FILED = ("Nothing of this note is filed from this second reading: wherever the "
               "filing uses the note's lines, they are the standard reader's.")
_SECOND = "“Here” is the second reading, of the workbook's layout."


def reading_questions(findings, acknowledged=()) -> list:
    """Questions from the proof of the layout read (app.reading.findings):
    one per finding at warning level or above that the CS can act on, each
    answered "seen — the workbook is right" or by uploading a corrected
    workbook. A figure only the layout read finds on a statement is asked
    too (it is not in the filing). Where the two readers took different
    sheets for a statement, that one question stands for its figures.

    Blocking (Generate, sign-off and download wait): the readers disagreeing
    on a statement figure that is filed, and a statement filed from a sheet
    other than the one the layout read takes — seeing that one is the CS
    saying the sheet chosen is right. Each question says whose figure is
    filed ("filed"); a doubted note is never filed from the layout read.
    More than _READING_MANY disagreements of one kind on one statement are
    one question that lists every one of them ("items").
    `acknowledged` = finding ids the CS has seen; a finding that changes has
    a new id and is asked again."""
    findings = findings or []
    other_sheet = {(f.get("detail") or {}).get("section") for f in findings
                   if f["code"] == "RULE_READER_OTHER_SHEET"}
    runs, order = {}, []
    for f in findings:
        code, group = f["code"], (f.get("detail") or {}).get("group")
        on_statement = code in _READERS and group in _STATEMENTS
        if code not in _READING_CODES or (code in _READERS and group in other_sheet):
            continue
        if f["severity"] == "info" and not (code == "LAYOUT_READER_ONLY" and on_statement):
            continue
        key = (code, group) if code in _READERS else f["id"]
        if key not in runs:
            order.append(key)
        runs.setdefault(key, []).append(f)
    out = []
    for key in order:
        fs = runs[key]
        code, d = fs[0]["code"], fs[0].get("detail") or {}
        on_statement = code in _READERS and d.get("group") in _STATEMENTS
        other = code == "RULE_READER_OTHER_SHEET" and bool(
            d.get("rule_sheet") and d.get("layout_sheet"))
        blocking = other or (code in _READERS[:2] and on_statement)
        about_note = bool(d.get("note")) or (code in _READERS and not on_statement)
        filed = (_SHEET_FILED if other else _FILED if blocking
                 else _NOTE_FILED if about_note else "")
        for part in ([fs] if len(fs) > _READING_MANY else [[f] for f in fs]):
            ids = [f["id"] for f in part if f["id"] not in acknowledged]
            if not ids:
                continue
            first, cells = part[0], [c for f in part for c in f.get("cells") or []]
            if len(part) > 1:
                title = services.SECTION_TITLE.get(key[1], key[1])
                text = (f"{title}: {len(part)} figures are read differently by the two "
                        "readers — every one is listed below.")
                detail = ""
            else:
                text = first["message"]
                detail = ("Cells: " + ", ".join(cells[:8]) + ("…" if len(cells) > 8 else "")
                          + ".") if cells else ""
            if code == "LAYOUT_READER_ONLY":
                detail += (" This figure is not in the filing: only the second reading "
                           "(of the workbook's layout) finds it.")
            elif code in _READERS or other:
                detail += " " + _SECOND
            if blocking:
                detail += f" {filed} Generate, sign-off and download wait until you have seen this."
            elif filed:
                detail += " " + filed
            q = _q("reading-" + ids[0] + (f"-{len(ids)}" if len(ids) > 1 else ""),
                   "reading", READING_GROUP, text, detail.strip(), "tick",
                   action="records, under your name, that you have seen it and the "
                          "workbook is right",
                   ids=ids, code=code, cells=cells, filed=filed,
                   items=[f["message"] for f in part] if len(part) > 1 else [],
                   button="Seen — the sheet chosen is right" if other
                   else "Seen — the workbook is right",
                   sheets=code in _READING_SHEETS)
            q["blocking"] = blocking
            out.append(q)
    return out


# ---- the list ----------------------------------------------------------
def open_questions(cin, fy, *, rows, memory, db, xlsx, overrides, last_year_xml,
                   profile, report_docx=None, generated=None, reading=(),
                   documents=None) -> list:
    """Everything the CS still has to answer: blocking first (totals and
    decisions, missing company details, then statement lines by statement in
    workbook order), details carried from last year last.

    generated: what run_checks() returned, when the caller already has it;
    None runs it here (a few seconds); False leaves out the kinds that need
    the workbook re-read (CHECKS) — the page loads those separately.
    reading: reading_questions(), when the workbook's layout was read."""
    rows = overlay(rows, memory)
    out = []
    if generated is not False and xlsx:
        out += total_questions(rows, memory, db, xlsx, overrides, fy)
        if generated is None:
            generated = run_checks(cin, fy, memory=memory, db=db, xlsx=xlsx,
                                   overrides=overrides, last_year_xml=last_year_xml,
                                   report_docx=report_docx)
        out += decision_questions(generated, {q["element"] for q in out})
    return (out + missing_questions(db, profile) + list(reading)
            + mapping_questions(rows, db)
            + carried_questions(memory, db, last_year_xml, fy, documents))


def summary(questions) -> dict:
    by_kind = {}
    for q in questions:
        by_kind[q["kind"]] = by_kind.get(q["kind"], 0) + 1
    return {"total": len(questions), "by_kind": by_kind,
            "blocking": sum(1 for q in questions if q["blocking"])}


def grouped(questions) -> list:
    """[(heading, [questions])] in list order."""
    return [(g, list(qs)) for g, qs in groupby(questions, key=lambda q: q["group"])]

"""The layout read wired into the wizard (app/reading.py + routes): cached per
workbook off the request, sheet / unit choice on the Sheets step, verify()'s
findings as questions, generic note lines, the "how we read it" download.
Synthetic workbooks (tests/test_layout.py builders); the layout always comes
through read_layout's decide_fn seam — no thread, no API call."""

import io
import json
import os
import time

import openpyxl

from app import create_app, questions, reading, services
from app import db as appdb
from extraction.layout import read_layout
from matcher.memory import ClientMemory
from tests.test_layout import ANSWER, answer, build, cols, _grid

CIN, FY, CS = "U00000KA2000PTC000001", "2024-25", "Test CS"
CASH = {1: ("Particulars", "31 March 2025", "31 March 2024"),
        2: ("Receipts from customers", 500400, 400300),
        3: ("Payments to suppliers", -300100, -250200),
        4: ("Net movement", 200300, 150100)}
OLD_BS = {1: ("Some Company Private Limited",),
          3: ("Particulars", "Note", "31 March 2024", "31 March 2023"),
          4: ("EQUITY AND LIABILITIES",),
          5: ("Share capital", 3, 500000, 500000),
          6: ("TOTAL", "", 500000, 500000),
          7: ("ASSETS",),
          8: ("Cash and cash equivalents", "", 500000, 500000),
          9: ("TOTAL", "", 500000, 500000)}


def with_sheet(path, title, grid):
    wb = openpyxl.load_workbook(path)
    _grid(wb.create_sheet(title), grid)
    wb.save(path)
    return path


class Filing:
    """A started filing behind a Flask test client; decide = the layout
    answer (None: no key, no layout — the wizard as it was)."""

    def __init__(self, tmp, decide=None):
        cfg = {"APP_DB": os.path.join(str(tmp), "app.db"),
               "CLIENTS_ROOT": os.path.join(str(tmp), "clients"), "TESTING": True}
        self.asked = []
        if decide is not None:
            cfg["LAYOUT_DECIDE_FN"] = lambda prompt: (self.asked.append(prompt), decide)[1]
        self.app = create_app(cfg)
        self.c = self.app.test_client()
        self.dir = os.path.join(cfg["CLIENTS_ROOT"], CIN, "filings", FY)
        assert self.c.post("/start", data={
            "cs_name": CS, "cin": CIN, "name": "Example Private Limited",
            "fy": FY, "taxonomy": "C&I"}).status_code == 302

    def upload(self, path):
        with open(path, "rb") as fh:
            return self.c.post("/upload", content_type="multipart/form-data",
                               data={"financials": (fh, "fs.xlsx")})

    def has(self, name):
        return os.path.exists(os.path.join(self.dir, name))

    def json(self, name):
        with open(os.path.join(self.dir, name)) as fh:
            return json.load(fh)

    def page(self, url):
        r = self.c.get(url)
        assert r.status_code == 200, (url, r.status_code, r.headers.get("Location"))
        return " ".join(r.get_data(as_text=True).split())

    def memory(self):
        return ClientMemory(CIN, clients_root=self.app.config["CLIENTS_ROOT"],
                            db=self.app.taxonomy)

    def audit(self):
        con = appdb.connect(self.app.config["APP_DB"])
        try:
            return [dict(r) for r in appdb.audit_for(con, CIN, FY)]
        finally:
            con.close()


def selected(html, field):
    """The <option> chosen in the form's select `field`."""
    block = html.split(f'name="{field}"', 1)[1].split("</select>", 1)[0]
    import html as _html
    return next((_html.unescape(o.split(">", 1)[1].split("<", 1)[0]).strip()
                 for o in block.split("<option")[1:] if " selected" in o.split(">", 1)[0]), None)


# ---------------------------------------------------------------- 0. the pass
def test_without_a_key_nothing_is_started_and_pages_are_unchanged(tmp_path):
    f = Filing(tmp_path)
    assert f.upload(build(tmp_path)).headers["Location"].endswith("/process")
    assert not f.has(reading.LAYOUT_FILE)
    for url in ("/process", "/sheets"):
        html = f.page(url)
        assert "layout-status" not in html and "reading the workbook" not in html
    assert f.c.post("/process").headers["Location"].endswith("/review")
    assert not f.has(reading.FINDINGS_FILE)
    assert "about how the workbook was read" not in f.page("/review")
    assert 'data-q="reading"' not in f.page("/questions")
    # the download still works, from the rule readers
    wb = openpyxl.load_workbook(io.BytesIO(f.c.get("/reading.xlsx").data))
    assert wb["Balance Sheet"]["A5"].value == "Share capital"


def test_upload_reads_the_layout_once_and_keeps_it_for_that_workbook(tmp_path):
    f = Filing(tmp_path, ANSWER)
    p = build(tmp_path)
    assert f.upload(p).headers["Location"].endswith("/process")   # both readings agree
    rec = f.json(reading.LAYOUT_FILE)
    assert rec["status"] == "ok" and rec["workbook_sha256"] == reading.workbook_hash(p)
    assert len(f.asked) == 1
    xlsx = os.path.join(f.dir, "uploads", "financials_fs.xlsx")
    lay, direct = reading.load_layout(f.dir, xlsx), read_layout(xlsx, decide_fn=lambda prompt: ANSWER)
    assert (lay.statements, lay.notes, lay.sheets) == (direct.statements, direct.notes, direct.sheets)
    assert "Layout read." in f.page("/process") and "Layout read." in f.page("/sheets")
    # no figure was sent: the prompt carries tokens, never a value of the workbook
    assert "500000" not in f.asked[0] and "1150000" not in f.asked[0]
    # pages do not start it again; a new workbook discards it and reads afresh
    f.page("/sheets")
    assert len(f.asked) == 1
    f.c.post("/process")
    assert f.has(reading.FINDINGS_FILE)
    p2 = build(tmp_path, name="other.xlsx", Sheet1={"A8": "Trade payables to others"})
    f.upload(p2)
    assert len(f.asked) == 2 and not f.has(reading.FINDINGS_FILE)
    assert f.json(reading.LAYOUT_FILE)["workbook_sha256"] == reading.workbook_hash(p2)


def test_a_layout_of_another_workbook_is_never_used(tmp_path):
    p, other = build(tmp_path), build(tmp_path, name="b.xlsx", Sheet1={"A8": "Creditors"})
    d = str(tmp_path)
    assert reading.start(d, p, run=lambda job: job(), decide_fn=lambda prompt: ANSWER)
    assert reading.status(d, p)["state"] == "ok" and reading.load_layout(d, p) is not None
    assert reading.status(d, other)["state"] == "none"
    assert reading.load_layout(d, other) is None
    assert reading.findings(d, other) is None and reading.note_lines(d, other) == {}
    assert not reading.start(d, p, run=lambda job: job())          # done: not read twice


def test_running_does_not_last_forever_and_can_be_restarted(tmp_path):
    p, d = build(tmp_path), str(tmp_path)
    jobs = []
    assert reading.start(d, p, run=jobs.append, decide_fn=lambda prompt: ANSWER)
    assert reading.status(d, p)["state"] == "running" and reading.load_layout(d, p) is None
    assert not reading.start(d, p, run=jobs.append)                # one at a time
    rec = json.load(open(os.path.join(d, reading.LAYOUT_FILE)))
    # the server was restarted (its process is gone), or the pass is older
    # than any pass can be: not running any more
    for change in ({"pid": 2 ** 22 + 12345}, {"started_at": time.time() - reading.RUNNING_TIMEOUT - 1}):
        json.dump({**rec, **change}, open(os.path.join(d, reading.LAYOUT_FILE), "w"))
        st = reading.status(d, p)
        assert st["state"] == "failed" and "interrupted" in st["error"]
    assert reading.start(d, p, run=lambda job: job(), decide_fn=lambda prompt: ANSWER)
    assert reading.status(d, p)["state"] == "ok"
    jobs[0]()                                    # the abandoned pass finishing late
    assert reading.status(d, p)["state"] == "ok"     # does not overwrite the newer one


def test_a_failed_pass_says_so_and_the_wizard_carries_on(tmp_path):
    f = Filing(tmp_path, "this is not a layout")
    assert f.upload(build(tmp_path)).headers["Location"].endswith("/process")
    assert f.json(reading.LAYOUT_FILE)["status"] == "failed"
    html = f.page("/process")
    assert "Layout could not be read — using the standard reader." in html
    assert "tried again in a minute" in html and "Try again" not in html
    assert f.c.post("/process").headers["Location"].endswith("/review")
    assert not f.has(reading.FINDINGS_FILE) and 'data-q="reading"' not in f.page("/questions")
    assert "chosen by reading the workbook" not in f.page("/sheets")
    # each try is a model call: not within a minute of the failure …
    r = f.c.post("/layout/restart", data={"page": "process"})
    assert r.status_code == 200 and "tried again in a minute" in r.get_data(as_text=True)
    assert len(f.asked) == 1

    def a_minute_later():
        rec = f.json(reading.LAYOUT_FILE)
        rec["finished_at"] -= reading.RESTART_WAIT + 1
        with open(os.path.join(f.dir, reading.LAYOUT_FILE), "w") as fh:
            json.dump(rec, fh)
    # … then "Try again" runs it again (and fails again, honestly) …
    for n in range(1, reading.RESTART_MAX + 1):
        a_minute_later()
        assert "Try again" in f.page("/process")
        r = f.c.post("/layout/restart", data={"page": "process"})
        assert "could not be read" in r.get_data(as_text=True) and len(f.asked) == 1 + n
    # … and after three tries for this workbook only a new upload reads it again
    a_minute_later()
    html = f.page("/process")
    assert "tried 3 times" in html and "Try again" not in html
    f.c.post("/layout/restart", data={"page": "process"})
    assert len(f.asked) == 1 + reading.RESTART_MAX
    f.upload(build(tmp_path, name="again.xlsx"))
    assert len(f.asked) == 2 + reading.RESTART_MAX and f.json(reading.LAYOUT_FILE)["restarts"] == 0


def test_restart_is_refused_while_a_pass_runs(tmp_path):
    p, d, jobs = build(tmp_path), str(tmp_path), []
    assert reading.start(d, p, run=jobs.append, decide_fn=lambda prompt: ANSWER)
    assert not reading.start(d, p, run=jobs.append, by_hand=True) and len(jobs) == 1
    jobs[0]()
    assert reading.status(d, p)["state"] == "ok"
    assert not reading.start(d, p, run=jobs.append, by_hand=True)      # done: nothing to redo


def test_status_line_polls_while_running(tmp_path):
    f = Filing(tmp_path, ANSWER)
    f.app.config["LAYOUT_RUN"] = lambda job: None                # started, never finishes
    f.upload(build(tmp_path))
    html = f.page("/process")
    assert "Reading the workbook's layout… about a minute" in html
    assert 'hx-get="/layout/status?page=process"' in html and 'hx-trigger="every 5s"' in html
    assert f.c.post("/process").headers["Location"].endswith("/review")   # never waited for
    assert not f.has(reading.FINDINGS_FILE)
    assert "Reading the workbook's layout" in f.c.get("/layout/status?page=sheets").get_data(as_text=True)


# ---------------------------------------------------------------- 1. sheets
def test_sheets_step_shows_what_the_layout_chose_and_the_unit_cell(tmp_path):
    f = Filing(tmp_path, ANSWER)
    f.upload(build(tmp_path))
    html = f.page("/sheets")
    assert selected(html, "sheet_BS").startswith("Sheet1 · chosen by reading the workbook")
    assert "It states its figures in <strong>rupees</strong> (<span class=\"src\">Sheet1!D2</span>)" in html
    assert "The workbook does not say what unit its figures are in" in html      # the P&L
    assert selected(html, "scale_BS") == "Rupees (as-is)"
    assert not f.has("sheet_config.json")            # shown, never saved for the CS


def test_a_statement_only_the_layout_finds_brings_up_the_picker(tmp_path):
    p = with_sheet(build(tmp_path), "Working 3", CASH)
    found = dict(ANSWER, statements=ANSWER["statements"] + [
        {"kind": "cash_flow", "sheet": 5, "header_row": 1, "first_row": 2, "last_row": 4,
         "unit": "unknown", "columns": cols("A:caption B:cy C:py")}])
    plain = Filing(tmp_path / "plain")
    assert plain.upload(p).headers["Location"].endswith("/process")     # today: read as-is
    f = Filing(tmp_path / "laid", found)
    assert f.upload(p).headers["Location"].endswith("/sheets")
    assert f.c.post("/process").headers["Location"].endswith("/sheets")  # the gate holds
    assert f.c.get("/generate").headers["Location"].endswith("/sheets")
    html = f.page("/sheets")
    assert selected(html, "sheet_CFS") == "Working 3 · chosen by reading the workbook"
    r = f.c.post("/sheets", data={"sheet_BS": "Sheet1", "scale_BS": 1, "sheet_PL": "Sheet2",
                                  "scale_PL": 1, "sheet_CFS": "Working 3", "scale_CFS": 1})
    assert r.headers["Location"].endswith("/process")
    assert f.json("sheet_config.json")["CFS"] == {"sheet": "Working 3", "scale": 1}
    assert f.c.post("/process").headers["Location"].endswith("/review")


def test_scale_suggestions_that_disagree_preselect_nothing(tmp_path):
    p = build(tmp_path)                  # nothing the rule reader takes for a scale
    assert Filing(tmp_path / "plain").upload(p).headers["Location"].endswith("/process")
    f = Filing(tmp_path, answer(BS={"unit": "thousands"}))       # the layout: thousands
    assert f.upload(p).headers["Location"].endswith("/sheets")
    assert f.c.post("/process").headers["Location"].endswith("/sheets")
    html = f.page("/sheets")
    assert selected(html, "scale_BS") == "— Choose what the figures are in —"
    assert "No scale is pre-selected for it:" in html and "Sheet1!D2" in html
    assert selected(html, "scale_PL") == "Rupees (as-is)"         # only one opinion: as today
    form = {"sheet_BS": "Sheet1", "sheet_PL": "Sheet2", "scale_PL": 1}
    # no scale chosen: refused, naming both suggestions and the cell stating the unit
    for missing in ({}, {"scale_BS": ""}):
        r = f.c.post("/sheets", data={**form, **missing})
        said = " ".join(__import__("html").unescape(r.get_data(as_text=True)).split())
        assert r.status_code == 200 and not f.has("sheet_config.json")
        assert ("the sheet states thousands (Sheet1!D2), which suggests '000 (Thousands), "
                "but its cells suggest Rupees (as-is)") in said
    # the CS decides: what is chosen is what is saved and read
    f.c.post("/sheets", data={**form, "scale_BS": 1})
    assert f.json("sheet_config.json")["BS"]["scale"] == 1
    f.c.post("/process")
    assert {r["cy_value"] for r in f.json("review.json") if r["label"] == "Share capital"} == {"500000"}


def test_scale_suggestions_that_agree_or_stand_alone_are_the_default(tmp_path):
    # both readings say thousands: pre-selected (still only a default)
    p = build(tmp_path, Sheet1={"D2": "Rs. in thousands"})
    f = Filing(tmp_path / "agree", answer(BS={"unit": "thousands"}))
    assert f.upload(p).headers["Location"].endswith("/sheets")
    html = f.page("/sheets")
    assert selected(html, "scale_BS") == "'000 (Thousands)" and "No scale is pre-selected" not in html
    assert not f.has("sheet_config.json")
    # the layout has no opinion (unit not stated): the rule reader's suggestion, as today
    f = Filing(tmp_path / "rule", answer(BS={"unit": "unknown", "unit_cell": None}))
    f.upload(p)
    assert selected(f.page("/sheets"), "scale_BS") == "'000 (Thousands)"
    # the rule reader has no opinion (it does not know the sheet): the layout's
    p = with_sheet(build(tmp_path, name="cash.xlsx"), "Working 3", CASH)
    found = dict(ANSWER, statements=ANSWER["statements"] + [
        {"kind": "cash_flow", "sheet": 5, "header_row": 1, "first_row": 2, "last_row": 4,
         "unit": "lakhs", "columns": cols("A:caption B:cy C:py")}])
    f = Filing(tmp_path / "layout", found)
    f.upload(p)
    assert selected(f.page("/sheets"), "scale_CFS") == "Lakhs"


def test_another_years_sheet_is_never_preselected_or_forced(tmp_path):
    p = with_sheet(build(tmp_path), "Earlier", OLD_BS)
    old = {"kind": "balance_sheet", "sheet": 5, "header_row": 3, "first_row": 4, "last_row": 9,
           "unit": "rupees", "columns": cols("A:caption B:note_ref C:cy D:py")}
    wrong = dict(ANSWER, statements=[old, ANSWER["statements"][1]], notes=[])
    f = Filing(tmp_path, wrong)
    assert f.upload(p).headers["Location"].endswith("/sheets")
    html = f.page("/sheets")
    assert "found the Balance Sheet on “Earlier”, but that sheet is dated 2024" in html
    assert selected(html, "sheet_BS").startswith("Sheet1 ·")          # this year's, as today
    assert "chosen by reading the workbook" not in selected(html, "sheet_BS")
    r = f.c.post("/sheets", data={"sheet_BS": "Earlier", "scale_BS": 1,
                                  "sheet_PL": "Sheet2", "scale_PL": 1})
    assert r.status_code == 200 and "not this filing's year" in " ".join(r.get_data(as_text=True).split())
    assert not f.has("sheet_config.json")


def test_the_sheet_not_chosen_is_explained(tmp_path):
    p = with_sheet(build(tmp_path), "Earlier", OLD_BS)
    flagged = dict(ANSWER, sheets=ANSWER["sheets"] + [{"sheet": 5, "role": "older_year_copy"}])
    f = Filing(tmp_path, flagged)
    assert f.upload(p).headers["Location"].endswith("/sheets")        # two candidates, as today
    html = f.page("/sheets")
    assert selected(html, "sheet_BS").startswith("Sheet1 · chosen by reading the workbook")
    assert "“Earlier” was not chosen: it holds an earlier year." in html


# ---------------------------------------------------------------- 2. questions
def _disagreeing(tmp_path):
    """The layout takes a working column for this year's figures: the two
    readers differ on four balance-sheet lines."""
    p = build(tmp_path, Sheet1={"E3": "Working", "E5": 500001, "E6": 345601, "E7": 210301,
                                "E8": 94101})
    f = Filing(tmp_path, answer(BS={"columns": cols("A:caption B:note_ref E:cy D:py")}))
    assert f.upload(p).headers["Location"].endswith("/process")
    assert f.c.post("/process").headers["Location"].endswith("/review")
    return f


def _reading(f):
    with f.app.test_request_context():
        return questions.reading_questions(f.json(reading.FINDINGS_FILE)["findings"],
                                           reading.acknowledged(f.dir))


def test_findings_are_stored_and_asked_and_a_filed_figure_blocks(tmp_path):
    f = _disagreeing(tmp_path)
    found = f.json(reading.FINDINGS_FILE)["findings"]
    assert all(x["id"] == reading.finding_id(x) for x in found)
    qs = _reading(f)
    differs = [q for q in qs if q["code"] == "RULE_READER_DIFFERS"]
    assert len(differs) == 1 and differs[0]["blocking"] and len(differs[0]["ids"]) == 4
    assert "4 figures are read differently" in differs[0]["question"]
    assert "The figure filed is the standard (rule-based) reader's." in differs[0]["detail"]
    assert len(differs[0]["items"]) == 4 and all("rule-based reader" in m for m in differs[0]["items"])
    assert all(q["kind"] == "reading" and q["group"] == questions.READING_GROUP for q in qs)
    # info-level findings are not questions
    asked = {i for q in qs for i in q["ids"]}
    assert not any(x["id"] in asked for x in found
                   if x["severity"] == "info" and x["code"] != "LAYOUT_READER_ONLY")
    # Review counts them; Questions lists them; Generate refuses on the blocking ones
    review = f.page("/review")
    assert f"{len(qs)} questions about how the workbook was read" in review
    assert "Generate waits until you have seen" in review
    page = f.page("/questions")
    assert page.count('data-q="reading"') == len(qs) and "Seen — the workbook is right" in page
    assert "Upload a corrected workbook" in page
    html = f.page("/generate") and " ".join(f.c.post("/generate").get_data(as_text=True).split())
    assert "The figure filed is the standard (rule-based) reader&#39;s." in html
    assert not f.has("generated.xml")
    # a grouped question lists every finding, and "Seen" is refused until the list was opened
    assert "Show all 4" in page and page.count("<li>Balance Sheet: ") >= 4
    assert f.c.post("/questions/reading", data={"id": differs[0]["id"]}).status_code == 400
    assert not f.has(reading.ACK_FILE)
    # the tie-out gate is exactly what it was
    assert f.json("tieout.json") is not None


def test_seen_is_recorded_with_the_name_and_unblocks_only_that_finding(tmp_path):
    f = _disagreeing(tmp_path)
    blocking = [q for q in _reading(f) if q["blocking"]]
    assert blocking
    assert f.c.post("/questions/reading", data={"id": "reading-nope"}).status_code == 400
    for q in blocking:
        r = f.c.post("/questions/reading", data={"id": q["id"], "listed": "1"})
        assert r.status_code == 200 and "Seen — the workbook is right" in r.get_data(as_text=True)
    acks = f.json(reading.ACK_FILE)
    assert {i for q in blocking for i in q["ids"]} == set(acks)
    assert {a["by"] for a in acks.values()} == {CS}
    seen = [a for a in f.audit() if a["action"] == "reading_seen"]
    assert len(seen) == len(blocking) and {a["confirmed_by"] for a in seen} == {CS}
    assert not [q for q in _reading(f) if q["blocking"]]
    html = " ".join(f.c.post("/generate").get_data(as_text=True).split())
    assert "reader&#39;s." not in html and "READING_NOT_SEEN" not in html
    # answered twice: nothing to answer
    assert f.c.post("/questions/reading", data={"id": blocking[0]["id"], "listed": "1"}).status_code == 400
    # a new workbook: the old acknowledgements describe the old workbook
    f.upload(build(tmp_path, name="next.xlsx"))
    assert not f.has(reading.ACK_FILE)


def _finding(code, severity="warning", message="m", cells=(), **detail):
    x = {"code": code, "severity": severity, "message": message, "cells": list(cells),
         "detail": detail}
    return dict(x, id=reading.finding_id(x))


def test_which_findings_become_questions():
    found = [
        _finding("NOTE_TIES", "info"), _finding("BS_SIDES_DIFFER", "info", "paise"),
        _finding("LAYOUT_ANSWER_DROPPED"), _finding("CAPTION_DIFFERS"),
        _finding("UNREAD_FIGURE", "error", "unread", ["S!C5"]),
        _finding("TOTAL_NOT_PROVEN", message="total", cells=["S!C9"]),
        _finding("BS_SIDES_DIFFER", "error", "sides"), _finding("NOTE_NOT_TIED", "error", "tie"),
        _finding("RULE_READER_DIFFERS", "error", "bs figure", group="BS", figure="a#1|cy"),
        _finding("RULE_READER_DIFFERS", "error", "note figure", group="ppe", figure="x|net"),
        _finding("RULE_READER_ONLY", "warning", "pl only", group="PL", figure="b#1|cy"),
        _finding("RULE_READER_ONLY", "info", "note only", group="note: borrowings"),
        _finding("LAYOUT_READER_ONLY", "info", "bs layout only", group="BS", figure="c#1|cy"),
        _finding("LAYOUT_READER_ONLY", "info", "note layout only", group="ppe"),
        _finding("RULE_READER_OTHER_SHEET", message="cfs sheet", section="CFS",
                 rule_sheet=None, layout_sheet="Working 3"),
        _finding("RULE_READER_DIFFERS", "error", "cfs figure", group="CFS", figure="d#1|cy"),
        _finding("NOTE_TOTAL_MISMATCH", message="note total", note="Borrowings", at="N!5")]
    qs = questions.reading_questions(found)
    assert [(q["question"], q["blocking"]) for q in qs] == [
        ("unread", False), ("total", False), ("sides", False), ("tie", False),
        ("bs figure", True), ("note figure", False), ("pl only", True),
        ("bs layout only", False), ("cfs sheet", False), ("note total", False)]
    assert "not in the filing" in next(q for q in qs if q["question"] == "bs layout only")["detail"]
    assert next(q for q in qs if q["question"] == "cfs sheet")["sheets"]
    # who supplies what is said per question, and never the wrong way round
    said = {q["question"]: q["detail"] for q in qs}
    assert "The figure filed is the standard (rule-based) reader's." in said["bs figure"]
    for about_a_note in ("note figure", "note total", "tie"):
        assert "figure filed is" not in said[about_a_note]
    assert "Nothing of this note is filed from this second reading" in said["note figure"]
    assert "Nothing of this note is filed from this second reading" in said["note total"]
    # seen: not asked again — until the finding changes
    acked = {qs[0]["ids"][0], qs[4]["ids"][0]}
    left = questions.reading_questions(found, acked)
    assert [q["question"] for q in left] == [q["question"] for q in qs if q["ids"][0] not in acked]
    found[4] = _finding("UNREAD_FIGURE", "error", "unread", ["S!C6"])
    assert questions.reading_questions(found, acked)[0]["question"] == "unread"
    assert questions.reading_questions(None) == [] and questions.reading_questions([]) == []


# ---------------------------------------------------------------- 3. note lines
def test_generic_note_lines_come_from_the_layout_and_fall_back(tmp_path, db):
    p = build(tmp_path)
    lay = read_layout(p, decide_fn=lambda prompt: ANSWER)
    title = services.load_classification_notes(db)[0]["note_title"]
    # the rule reader finds the title first as a balance-sheet caption (the
    # sheet has no statement name) and takes the statement's next line
    rule = [(l.label, l.source.sheet) for l in services.note_lines_for(p, title)]
    assert rule == [("Trade payables", "Sheet1")]
    from extraction.layout import read_notes
    laid = read_notes(p, lay)["note_lines"]
    got = services.note_lines_for(p, title, laid)
    assert [(l.label, l.value, l.py_value, l.source.sheet, l.source.cell) for l in got] == [
        ("Term loan from bank", 150300, 120200, "Notes", "D28"),
        ("Loans from directors", 60000, 60000, "Notes", "D29")]
    # no such note in the layout, or no layout: the rule reader's lines
    assert [(l.label, l.source.sheet) for l in
            services.note_lines_for(p, title, {"Other note": got})] == rule
    assert [(l.label, l.source.sheet) for l in services.note_lines_for(p, title, {})] == rule


def test_classify_screen_and_confirmations_follow_the_layout_lines(tmp_path):
    p = build(tmp_path)
    plain = Filing(tmp_path / "plain")
    plain.upload(p)
    assert "Trade payables" in plain.page("/classify")
    f = Filing(tmp_path / "laid", ANSWER)
    f.upload(p)
    html = f.page("/classify")
    assert "Term loan from bank" in html and "Trade payables" not in html
    # a confirmation keyed by the caption survives the change of reader …
    db, mem = f.app.taxonomy, f.memory()
    note = services.load_classification_notes(db)[0]
    from matcher.members import axis_member_options
    members = {ax["qname"]: axis_member_options(db, ax["qname"])[0]["member"] for ax in note["axes"]}
    for label in ("Term loan from bank", "Trade payables"):
        services.confirm_classification(mem, label, note["element"], members, confirmed_by=CS)
    xlsx = os.path.join(f.dir, "uploads", "financials_fs.xlsx")
    rows = services.classify_lines(xlsx, db, f.memory(), reading.note_lines(f.dir, xlsx))[0]["rows"]
    assert [(r["label"], r["confirmed"]) for r in rows] == [
        ("Term loan from bank", True), ("Loans from directors", False)]
    # … and one for a line the layout puts outside the note is said, not dropped silently
    f.c.post("/process")
    html = " ".join(f.c.post("/generate").get_data(as_text=True).split())
    assert "“Trade payables” (Sheet1!C8) was classified under" in html
    # without a layout nothing of the kind is said (the rule reader's lines are the lines)
    out = services.generate_from_confirmed(xlsx, FY, CIN, f.memory(), db)
    assert "NOTE_LINE_NOT_IN_NOTE" not in out["report"].codes()


# ---------------------------------------------------------------- 4. download
def test_how_we_read_it_download_carries_source_cells(tmp_path):
    f = Filing(tmp_path, ANSWER)
    f.upload(build(tmp_path))
    r = f.c.get("/reading.xlsx")
    assert r.status_code == 200 and "how-we-read" in r.headers["Content-Disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    ws = wb["Balance Sheet"]
    assert [c.value for c in ws[5]] == ["Share capital", "3", 500000, 500000, "Sheet1!C5", "Sheet1!D5"]
    assert "Notes read" in wb.sheetnames and "Profit and Loss" in wb.sheetnames
    assert 'href="/reading.xlsx"' in f.page("/process")
    f.c.post("/process")
    assert 'href="/reading.xlsx"' in f.page("/review")


# ---------------------------------------------------------------- review fixes
def probe(tmp_path, k=1, header=True, total=None, name="probe.xlsx"):
    """The reviewer's probe: a long-term and a short-term borrowings note one
    above the other, each with a line of the same caption (500 and 120)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Notes"
    rows = ([("Particulars", "31 March 2025")] if header else []) + [
        ("Long-term borrowings", None), ("Term loan from bank", 500 * k),
        ("Total", total if total is not None else 500 * k), (None, None),
        ("Short-term borrowings", None), ("Term loan from bank", 120 * k), ("Total", 120 * k)]
    for r, (a, b) in enumerate(rows, 1):
        ws.cell(r, 1, a)
        ws.cell(r, 2, b)
    os.makedirs(str(tmp_path), exist_ok=True)
    p = os.path.join(str(tmp_path), name)
    wb.save(p)
    return p


def probe_answer(first=3, last=8, title_cell="A2", **more):
    """One note region titled "Long-term borrowings" (by default overrunning
    into the short-term note underneath)."""
    return {"sheets": [{"sheet": 1, "role": "notes"}], "statements": [], "notes": [dict(
        {"kind": "other_note", "title": "Long-term borrowings", "title_cell": title_cell,
         "sheet": 1, "first_row": first, "last_row": last, "columns": "A:caption B:cy"}, **more)]}


def _note_through_gate(tmp_path, ans, case, **wb):
    d = os.path.join(str(tmp_path), case)
    p = probe(d, **wb)
    assert reading.start(d, p, run=lambda job: job(), decide_fn=lambda prompt: ans)
    lines, reader = services.note_lines_with_reader(p, "Long-term borrowings",
                                                    reading.note_lines(d, p))
    return [(l.label, int(l.value)) for l in lines], reader


def test_probe_a_region_running_into_the_next_note_reads_one_note(tmp_path):
    """review4/probe1.py as written: the region overruns into the second
    note; its lines stop at the first note's own total."""
    from extraction.layout import Column, Layout, Region, read_notes, read_statements, verify
    p = probe(tmp_path, header=False)
    reg = Region(kind="other_note", sheet="Notes", first_row=2, last_row=7,
                 columns=[Column(1, "caption", 1), Column(2, "cy", 1)],
                 title="Long-term borrowings")
    lay = Layout(document=p, model="x", notes=[reg])
    notes = read_notes(p, lay)
    assert {k: [(l.label, l.value) for l in v] for k, v in notes["note_lines"].items()} == {
        "Long-term borrowings": [("Term loan from bank", 500)]}
    # the overrun is still reported: the figures beneath the total were not read
    found = verify(p, lay, read_statements(p, lay), notes)
    unread = [f for f in found if f["code"] == "UNREAD_FIGURE"]
    assert unread and unread[0]["cells"] == ["Notes!B6", "Notes!B7"]
    assert unread[0]["detail"]["note"] == "Long-term borrowings"
    # and with no title cell to check, the layout's lines are not used at all
    from extraction.layout import proven_note_lines
    assert proven_note_lines(p, lay, notes, found) == {}


def test_layout_note_lines_are_used_only_when_proven(tmp_path, monkeypatch):
    one = [("Term loan from bank", 500)]
    # everything holds: the title cell says the title, the lines end at and
    # add up to the note's own total, the proof is clean
    assert _note_through_gate(tmp_path, probe_answer(last=4), "proven") == (one, "layout")
    # the region overruns into the next note: unread figures -> the rule reader
    assert _note_through_gate(tmp_path, probe_answer(last=8), "overrun") == (one, "standard")
    # the model calls the SHORT-term note "Long-term borrowings": its title
    # cell says otherwise, so its 120 never stands in for the long-term note
    assert _note_through_gate(tmp_path, probe_answer(7, 8, "A6"), "mistitled") == (one, "standard")
    assert _note_through_gate(tmp_path, probe_answer(7, 8, None), "untitled") == (one, "standard")
    # … nor when it borrows the long-term note's title cell for the short-term note's rows
    assert _note_through_gate(tmp_path, probe_answer(7, 8, "A2"), "borrowed") == (one, "standard")
    # no total in the range; a total the lines do not add up to
    assert _note_through_gate(tmp_path, probe_answer(last=3), "no-total") == (one, "standard")
    assert _note_through_gate(tmp_path, probe_answer(last=4), "not-adding",
                              total=510) == (one, "standard")
    # the proof did not run (verify failed): fail closed
    def boom(*a, **k):
        raise RuntimeError("proof failed")
    monkeypatch.setattr(reading, "verify", boom)
    assert _note_through_gate(tmp_path, probe_answer(last=4), "no-proof") == (one, "standard")


def _classified_values(out, db):
    """The distinct figures filed under the note's element (a fully classified
    note also files the members above its lines and its totals: same figure)."""
    element = services.load_classification_notes(db)[0]["element"]
    return sorted({int(str(f.value)) for f in out["facts"] if f.element == element})


def test_probe_500_is_filed_not_620(tmp_path, db):
    """The blocker: both notes hold a line "Term loan from bank"; the
    classification memory is keyed by caption; a region overrunning into the
    second note must not file 500 + 120 under the first. (The probe's
    figures x 1000: a filing is rounded to thousands.)"""
    d = str(tmp_path)
    p = probe(d, k=1000)
    assert reading.start(d, p, run=lambda job: job(), decide_fn=lambda prompt: probe_answer())
    note = services.load_classification_notes(db)[0]
    mem = ClientMemory(CIN, clients_root=os.path.join(d, "clients"), db=db)
    from matcher.members import axis_member_options
    members = {ax["qname"]: axis_member_options(db, ax["qname"])[0]["member"] for ax in note["axes"]}
    services.confirm_classification(mem, "Term loan from bank", note["element"], members,
                                    confirmed_by=CS)
    out = services.generate_from_confirmed(p, FY, CIN, mem, db,
                                           note_lines=reading.note_lines(d, p))
    assert _classified_values(out, db) == [500000]
    # the same through the raw layout read (what the wiring used to pass on)
    from extraction.layout import read_notes
    raw = read_notes(p, reading.load_layout(d, p))["note_lines"]
    assert [int(l.value) for l in raw["Long-term borrowings"]] == [500000]
    out = services.generate_from_confirmed(p, FY, CIN, mem, db, note_lines=raw)
    assert _classified_values(out, db) == [500000]


def test_classified_lines_that_do_not_add_up_to_the_statement_are_said(tmp_path):
    f = Filing(tmp_path, ANSWER)
    f.upload(build(tmp_path))
    f.c.post("/process")
    db = f.app.taxonomy
    note = services.load_classification_notes(db)[0]
    stmt = services.load_footnote_notes(db)[0]["element"]
    assert f.c.post("/confirm", data={"label": "Long-term borrowings", "section": "BS",
                                      "element": stmt}).status_code == 200
    from matcher.members import axis_member_options
    members = {ax["qname"]: axis_member_options(db, ax["qname"])[0]["member"] for ax in note["axes"]}

    def tie_warnings():
        xlsx = os.path.join(f.dir, "uploads", "financials_fs.xlsx")
        out = services.generate_from_confirmed(xlsx, FY, CIN, f.memory(), db,
                                               note_lines=reading.note_lines(f.dir, xlsx))
        return [x.message for x in out["report"].warnings if x.code == "CLASSIFIED_NOT_TIED"]
    assert tie_warnings() == []                      # nothing classified: nothing to compare
    services.confirm_classification(f.memory(), "Term loan from bank", note["element"], members,
                                    confirmed_by=CS)
    said = tie_warnings()                            # one of the two lines: 150 of 210
    assert len(said) == 1 and "“Long-term borrowings”" in said[0]
    assert "read by the reading of the workbook's layout" in said[0]
    assert "150,000" in said[0] and "210,000" in said[0]
    html = " ".join(f.c.post("/generate").get_data(as_text=True).split())
    assert "CLASSIFIED_NOT_TIED" in html             # a warning on Generate, not a block of its own
    services.confirm_classification(f.memory(), "Loans from directors", note["element"], members,
                                    confirmed_by=CS)
    assert tie_warnings() == []                      # both lines: ties to the statement
    assert "These lines were read by the reading of the workbook" in f.page("/classify")
    plain = Filing(tmp_path / "plain")               # without a layout the page says nothing new
    plain.upload(build(tmp_path, name="plain.xlsx"))
    assert "These lines were read by" not in plain.page("/classify")


def test_an_xml_generated_before_a_blocking_finding_is_held_back(tmp_path):
    import hashlib
    p = build(tmp_path, Sheet1={"E3": "Working", "E5": 500001, "E6": 345601, "E7": 210301,
                                "E8": 94101})
    f = Filing(tmp_path, answer(BS={"columns": cols("A:caption B:note_ref E:cy D:py")}))
    jobs = []
    f.app.config["LAYOUT_RUN"] = jobs.append         # the pass is still running …
    f.upload(p)
    f.c.post("/process")
    xml = b"<xbrl/>"                                  # … while an XML is generated and signed off
    with open(os.path.join(f.dir, "generated.xml"), "wb") as fh:
        fh.write(xml)
    with open(os.path.join(f.dir, "signoff.json"), "w") as fh:
        json.dump({"reviewer": CS, "sha256": hashlib.sha256(xml).hexdigest(),
                   "timestamp": "2026-11-10T00:00:00+00:00"}, fh)
    assert f.c.get("/download").status_code == 200 and f.c.get("/final").status_code == 200
    assert 'href="/final"' in f.page("/review")
    jobs[0]()                                        # the layout read finishes: readers disagree
    for r in (f.c.get("/download"), f.c.get("/final"),
              f.c.post("/signoff", data={"reviewer": CS, "attest": "yes"})):
        assert r.status_code == 302 and r.headers["Location"].endswith("/questions?held=1")
    assert f.json("signoff.json")["reviewer"] == CS  # not re-signed either
    html = f.page("/questions?held=1")
    assert "The XML is held back." in html and "Generate waits for this" in html
    assert 'href="/final"' not in f.page("/review")   # the File step is locked again
    for q in [q for q in _reading(f) if q["blocking"]]:
        assert f.c.post("/questions/reading", data={"id": q["id"], "listed": "1"}).status_code == 200
    assert f.c.get("/download").status_code == 200 and f.c.get("/final").status_code == 200
    assert "The XML is held back." not in f.page("/questions?held=1")


def test_filing_from_a_sheet_the_layout_did_not_choose_blocks_until_seen(tmp_path):
    from tests.test_layout import BS_ROWS
    p = with_sheet(build(tmp_path), "Copy", {**BS_ROWS, 8: ("Trade payables", "", 94100, 74700)})
    f = Filing(tmp_path, ANSWER)                      # the layout: the balance sheet is Sheet1
    assert f.upload(p).headers["Location"].endswith("/sheets")
    f.c.post("/sheets", data={"sheet_BS": "Copy", "scale_BS": 1, "sheet_PL": "Sheet2", "scale_PL": 1})
    assert f.c.post("/process").headers["Location"].endswith("/review")
    qs = _reading(f)
    other = [q for q in qs if q["code"] == "RULE_READER_OTHER_SHEET"]
    assert len(other) == 1 and other[0]["blocking"] and other[0]["sheets"]
    assert other[0]["button"] == "Seen — the sheet chosen is right"
    assert "filed from the sheet chosen on the Sheets step" in other[0]["detail"]
    assert not [q for q in qs if q["code"] in ("RULE_READER_DIFFERS", "RULE_READER_ONLY")
                and q["blocking"]]                    # the one question stands for its figures
    html = " ".join(f.c.post("/generate").get_data(as_text=True).split())
    assert "READING_NOT_SEEN" in html and "The statement is filed from the sheet chosen" in html
    r = f.c.post("/questions/reading", data={"id": other[0]["id"]})
    assert r.status_code == 200 and "Seen — the sheet chosen is right" in r.get_data(as_text=True)
    assert "READING_NOT_SEEN" not in f.c.post("/generate").get_data(as_text=True)


def test_download_writes_text_as_text_and_survives_a_bad_cached_layout(tmp_path):
    from extraction.layout import to_standard_workbook
    from extraction.model import ExtractionResult, LineItem, SourceRef
    risky = ["=1+1", "+cmd|' /C calc'!A0", "-2+3", "@SUM(A1)"]
    st = ExtractionResult(document="=doc.xlsx", line_items=[
        LineItem(label=c, section="BS", cy_value=10 + i, py_value=None,
                 cy_source=SourceRef("d", "=S", "C5"), py_source=None, note_ref="=7", row=5 + i)
        for i, c in enumerate(risky)], meta={"sections": {"BS": "=S"}, "headers": {}})
    out = to_standard_workbook(st, {"note_lines": {"=Note": [
        __import__("extraction.notes", fromlist=["NoteLine"]).NoteLine("=x", 5, SourceRef("d", "N", "B2"))]}},
        str(tmp_path / "read.xlsx"))
    wb = openpyxl.load_workbook(out)                  # formulas kept as formulas: none may exist
    cells = [c for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None]
    assert not [c.coordinate for c in cells if c.data_type == "f"]
    ws = wb["Balance Sheet"]
    assert [ws.cell(r, 1).value for r in range(4, 8)] == risky
    assert ws["B4"].value == "=7" and ws["E4"].value == "=S!C5" and ws["A1"].data_type == "s"
    assert [c.value for c in wb["Notes read"][2]][:2] == ["note: note", "x#1|cy"]
    # a cached layout that no longer reads the workbook: the standard readers' output, not a 500
    f = Filing(tmp_path, ANSWER)
    f.upload(build(tmp_path))
    rec = f.json(reading.LAYOUT_FILE)
    rec["layout"]["statements"][0]["sheet"] = "No such sheet"
    with open(os.path.join(f.dir, reading.LAYOUT_FILE), "w") as fh:
        json.dump(rec, fh)
    r = f.c.get("/reading.xlsx")
    assert r.status_code == 200
    assert openpyxl.load_workbook(io.BytesIO(r.data))["Balance Sheet"]["A5"].value == "Share capital"
    for url in ("/sheets", "/process", "/classify"):
        f.page(url)                                   # and no page breaks over it


def test_upload_says_what_is_sent_and_sheets_says_why_it_was_reached(tmp_path):
    sent = "is sent to the AI to read its layout"
    assert sent not in Filing(tmp_path / "off").page("/upload")
    p = with_sheet(build(tmp_path), "Working 3", CASH)
    found = dict(ANSWER, statements=ANSWER["statements"] + [
        {"kind": "cash_flow", "sheet": 5, "header_row": 1, "first_row": 2, "last_row": 4,
         "unit": "unknown", "columns": cols("A:caption B:cy C:py")}])
    f = Filing(tmp_path / "on", found)
    html = f.page("/upload")
    assert sent in html and "not its figures" in html and "CIN, PAN and e-mail masked" in html
    jobs = []
    f.app.config["LAYOUT_RUN"] = jobs.append          # the pass finishes after Process
    assert f.upload(p).headers["Location"].endswith("/process")
    assert f.c.post("/process").headers["Location"].endswith("/review")
    jobs[0]()
    assert f.c.post("/process").headers["Location"].endswith("/sheets")
    assert f.c.get("/generate").headers["Location"].endswith("/sheets")
    html = __import__("html").unescape(f.page("/sheets"))
    assert "Why you are on this page:" in html
    assert "Cash Flow Statement: reading the workbook's layout finds it on “Working 3”; read as-is no sheet is taken for it." in html
    assert "process the workbook again after you continue" in html
    # when the rules alone would have asked (two candidate sheets), nothing is added
    old = with_sheet(build(tmp_path, name="two.xlsx"), "Earlier", OLD_BS)
    g = Filing(tmp_path / "rules", ANSWER)
    g.upload(old)
    assert "Why you are on this page:" not in g.page("/sheets")

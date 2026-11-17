"""The Questions page (app/questions.py + app/routes_questions.py): every
open doubt as one list, each answer saved through the existing Review /
Generate code paths. Synthetic workbook, offline (no model is ever called)."""

import io
import json
import os

import pytest

from app import create_app, questions, services
from app import db as appdb
from engine.rounding import rounding_level
from matcher.memory import ClientMemory

CIN = "U00000KA2000PTC000001"
FY = "2024-25"
CS = "Test CS"

BS = (("Equity and liabilities", None, None),
      ("Owners money", 7654321, 6543210),
      ("Share capital", 1234567, 1234500),
      ("(a) Trade payables", None, None),
      ("(ii) Others", 222333, 111222),
      ("Assets", None, None),
      ("Cash and bank balances", 9111222, 8111222))
PL = (("Cost of materials consumed", 1000100, 900100),
      ("Employee benefits expense", 500050, 400050),
      ("Total expenses", 1500150, 1300150))


def _workbook() -> io.BytesIO:
    import openpyxl
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    for title, rows in (("Balance Sheet", BS), ("Profit and Loss", PL)):
        ws = wb.create_sheet(title)
        for r, row in enumerate((("Particulars", "31 March 2025",
                                  "31 March 2024"),) + rows, 1):
            for c, v in enumerate(row, 1):
                ws.cell(r, c, v)
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf


class Filing:
    """A started, uploaded and processed filing behind a Flask test client."""
    def __init__(self, tmp):
        self.app = create_app({"APP_DB": os.path.join(str(tmp), "app.db"),
                               "CLIENTS_ROOT": os.path.join(str(tmp), "clients"),
                               "TESTING": True})
        self.c = self.app.test_client()
        self.dir = os.path.join(self.app.config["CLIENTS_ROOT"], CIN, "filings", FY)
        assert self.c.post("/start", data={
            "cs_name": CS, "cin": CIN, "name": "Example Private Limited",
            "fy": FY, "taxonomy": "C&I"}).status_code == 302

    def process(self):
        self.c.post("/upload", content_type="multipart/form-data",
                    data={"financials": (_workbook(), "fs.xlsx")})
        assert self.c.post("/process").headers["Location"].endswith("/review")
        return self

    @property
    def db(self):
        return self.app.taxonomy

    def memory(self):
        return ClientMemory(CIN, clients_root=self.app.config["CLIENTS_ROOT"], db=self.db)

    def rows(self):
        with open(os.path.join(self.dir, "review.json")) as fh:
            return json.load(fh)

    def set_rows(self, change):
        """Rewrite review.json with change(row) applied (e.g. make a row green)."""
        rows = self.rows()
        for r in rows:
            change(r)
        with open(os.path.join(self.dir, "review.json"), "w") as fh:
            json.dump(rows, fh)

    def xlsx(self):
        up = os.path.join(self.dir, "uploads")
        return os.path.join(up, next(f for f in os.listdir(up) if f.endswith(".xlsx")))

    def questions(self, **kw):
        mem = self.memory()
        return questions.open_questions(
            CIN, FY, rows=self.rows(), memory=mem, db=self.db, xlsx=self.xlsx(),
            overrides=None, last_year_xml=None, profile=services.load_profile(mem), **kw)

    def audit(self):
        con = appdb.connect(self.app.config["APP_DB"])
        try:
            return appdb.audit_for(con, CIN, FY)
        finally:
            con.close()


@pytest.fixture
def filing(tmp_path):
    return Filing(tmp_path).process()


def _green(*labels):
    def change(r):
        if r["label"] in labels:
            r["confidence"] = "green"
    return change


def _by(qs, kind):
    return [q for q in qs if q["kind"] == kind]


def _for(qs, label):
    return next(q for q in qs if q.get("label") == label and q["kind"] == "mapping")


def _version(c, key):
    """The version of a carried detail as the page shows it — posted back with its key."""
    import re
    return re.search(f'name="key" value="{re.escape(key)}"><input type="hidden" name="version" '
                     'value="([^"]+)"', c.get("/questions").get_data(as_text=True)).group(1)


# ---------------------------------------------------------------- the list
def test_each_kind_appears_with_its_answer_type(filing, monkeypatch):
    filing.set_rows(_green("Share capital"))
    mem = filing.memory()                      # P&L settled -> its total is calculable
    mem.confirm("Cost of materials consumed", "CostOfMaterialsConsumed", section="PL",
                confirmed_by=CS)
    mem.confirm("Employee benefits expense", "EmployeeBenefitExpense", section="PL",
                confirmed_by=CS)
    mem.exclude("Total expenses", confirmed_by=CS, section="PL")
    monkeypatch.setattr(services, "carry_forward_pending", lambda m, db, xml, fy: [
        {"key": "company::pan", "group": "company", "label": "PAN", "value": "AAAAA0000A", "row": None},
        {"key": "directors::1", "group": "directors", "label": "Directors",
         "value": "Name: A Person; DIN: 00000001", "row": "A Person"},
    ], raising=False)
    decision = {"kind": "remap", "label": "Owners money", "section": "BS",
                "element": "ShareCapital", "exclude": ["Share capital"],
                "title": "'Owners money' is mapped to a total", "detail": "why",
                "button": "File it as Share capital", "resolves": 1}
    qs = filing.questions(generated={"decisions": [decision]})

    types = {q["kind"]: q["answer"]["type"] for q in qs}
    assert types == {"total": "yesno", "decision": "yesno", "missing": "text",
                     "agreed": "tick", "mapping": "choice", "carried": "tick"}
    for q in qs:                               # the shape every question has
        assert {"id", "kind", "group", "question", "detail", "answer", "action"} <= set(q)
    assert len({q["id"] for q in qs}) == len(qs)

    # blocking first, details carried from last year last
    assert [q["blocking"] for q in qs] == sorted((q["blocking"] for q in qs), reverse=True)
    assert qs[-1]["kind"] == "carried"

    total = next(q for q in _by(qs, "total") if q["element"] == "Expenses")
    assert "1,500,000" in total["question"]    # filed at the default rounding
    assert "Cost of materials consumed" in total["detail"]
    assert "CostOfMaterialsConsumed" not in total["question"] + total["detail"]

    assert _by(qs, "decision")[0]["form"]["exclude"] == ["Share capital"]
    missing = {q["anchor"] for q in _by(qs, "missing")}
    assert "f-name" in missing and all(q["endpoint"] == "wizard.company"
                                       for q in _by(qs, "missing"))

    # one tick per detail; a director's whole row is one detail
    carried = _by(qs, "carried")
    assert [q["keys"] for q in carried] == [["company::pan"], ["directors::1"]]
    assert "directors" in carried[1]["group"] and "A Person" in carried[1]["question"]

    agreed = _by(qs, "agreed")
    assert len(agreed) == 1 and agreed[0]["section"] == "BS" and agreed[0]["count"] == 1
    # a green line is not a question of its own; settled lines are none at all
    asked = {q["label"] for q in _by(qs, "mapping")}
    assert asked == {"Owners money", "(ii) Others", "Cash and bank balances"}

    s = questions.summary(qs)
    assert s["total"] == len(qs) and sum(s["by_kind"].values()) == len(qs)
    assert s["by_kind"]["carried"] == 2 and s["by_kind"]["mapping"] == 3
    assert s["blocking"] == len(qs) - 2


def test_mapping_question_reads_in_plain_words_and_names_its_sources(filing):
    def sources(r):
        if r["label"] == "Owners money":
            r["sources"] = {"last_year": ["ShareCapital"], "ai": "ShareCapital",
                            "firm": {"element": "ReservesAndSurplus", "clients": 2},
                            "search": r["proposed_element"]}
            r["candidates"] = [{"element": "ShareCapital", "label": "Share capital"},
                               {"element": "ReservesAndSurplus", "label": "Reserves and surplus"},
                               ] + r["candidates"]
            r["hint"] = "The AI chose ShareCapital instead."
    filing.set_rows(sources)
    q = _for(filing.questions(generated=False), "Owners money")
    assert q["id"] == "st-BS-1" and q["group"] == "Balance Sheet"
    assert "Owners money" in q["question"]
    for o in q["answer"]["options"]:           # no element name in what the CS reads
        if o["element"]:
            assert o["element"] not in q["question"]
            assert filing.db.element(o["element"]) is not None
    assert "7,654,321" in q["detail"] and "Balance Sheet!B3" in q["detail"]
    assert "The AI chose Share capital instead." in q["detail"]
    said = {o["value"]: o["said_by"] for o in q["answer"]["options"]}
    assert said["ShareCapital"] == ["last year's filing", "AI"]
    assert said["ReservesAndSurplus"] == ["2 other clients"]
    assert said[q["proposed"]] == ["search"]
    assert [o["value"] for o in q["answer"]["options"] if o["selected"]] == [q["proposed"]]
    assert q["answer"]["options"][-1]["value"] == questions.NOT_FILED


def test_list_runs_the_generate_checks_itself_and_degrades_without_stream_d(filing, monkeypatch):
    monkeypatch.delattr(services, "carry_forward_pending", raising=False)
    monkeypatch.delattr(services, "accept_carried", raising=False)
    qs = filing.questions()                    # generated=None: builds the filing, offline
    assert not _by(qs, "carried")
    assert {q["kind"] for q in qs} <= {"total", "decision", "missing", "agreed", "mapping"}
    assert filing.c.post("/questions/carried", data={"key": "company.pan"}).status_code == 404


# ---------------------------------------------------------------- the page
def test_page_needs_a_processed_workbook(tmp_path):
    f = Filing(tmp_path)
    r = f.c.get("/questions")
    assert r.status_code == 302 and r.headers["Location"].endswith("/process")
    assert create_app({"APP_DB": os.path.join(str(tmp_path), "b.db"),
                       "CLIENTS_ROOT": os.path.join(str(tmp_path), "c"), "TESTING": True}
                      ).test_client().get("/questions").headers["Location"].endswith("/")


def test_page_lists_questions_without_building_the_filing(filing, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the page must not process or generate on load")
    monkeypatch.setattr(services, "process_filing", boom)
    monkeypatch.setattr(services, "generate_from_confirmed", boom)
    html = filing.c.get("/questions").get_data(as_text=True)
    n = len(filing.questions(generated=False))
    assert f'<span id="q-count">{n}</span>' in html and "left" in html
    assert html.count('data-q="mapping"') == 7 and 'data-q="missing"' in html
    assert "Owners money" in html and "Not filed" in html
    assert 'hx-get="/questions/checks"' in html      # totals arrive afterwards
    assert html.count("<label") >= html.count("<select")     # a label per control


def test_checks_fragment_offers_totals_and_says_when_nothing_is_left(filing, monkeypatch):
    c = filing.c
    for label in ("Cost of materials consumed", "Employee benefits expense"):
        q = _for(filing.questions(generated=False), label)
        c.post("/questions/mapping", data={"label": label, "section": "PL",
                                           "element": q["proposed"]})
    c.post("/questions/mapping", data={"label": "Total expenses", "section": "PL",
                                       "element": questions.NOT_FILED})
    html = c.get("/questions/checks").get_data(as_text=True)
    assert 'data-q="total"' in html and "1,500,000" in html
    assert "Nothing left to answer" not in html

    # a calculated total is confirmed for the value shown, by the CS, audited
    r = c.post("/questions/total", data={"element": "Expenses"})
    assert r.status_code == 200 and "Saved" in r.get_data(as_text=True)
    assert r.headers["HX-Trigger"] == "q-refresh"
    mem = filing.memory()
    with rounding_level(services.filing_rounding_level(mem)):
        filed = services.confirmed_line_values(filing.xlsx(), filing.db, mem)
        now = {d["element"]: d for d in services.derive_totals(filed, filing.db, ["Expenses"])}
    assert mem.derived_confirmed("Expenses", services.derived_values_key(now["Expenses"]["values"]))
    assert mem._data["derived"]["Expenses"]["confirmed_by"] == CS
    assert any(e["action"] == "confirm_derived" and e["element"] == "Expenses"
               and e["confirmed_by"] == CS for e in filing.audit())
    assert not [q for q in filing.questions(generated=False) if q["kind"] == "total"]
    assert 'id="q-total-Expenses"' not in c.get("/questions/checks").get_data(as_text=True)

    # a total that can't be calculated is refused, with the reason
    r = c.post("/questions/total", data={"element": "Assets"})
    assert "Not saved" in r.get_data(as_text=True) and r.headers["HX-Reswap"] == "beforeend"
    assert not filing.memory().derived_confirmed("Assets")

    monkeypatch.setattr(questions, "open_questions", lambda *a, **k: [])
    assert "Nothing left to answer" in c.get("/questions/checks").get_data(as_text=True)


# ---------------------------------------------------------------- answers
def test_answering_a_mapping_question_confirms_it_under_the_cs_name(filing):
    q = _for(filing.questions(generated=False), "Share capital")
    r = filing.c.post("/questions/mapping", data={
        "label": "Share capital", "section": "BS", "element": "ShareCapital"})
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Saved" in html and "Undo" in html
    assert "HX-Retarget" not in r.headers
    rec = filing.memory().lookup("Share capital", "BS")
    assert rec["element"] == "ShareCapital"
    assert rec["provenance"]["confirmed_by"] == CS
    assert rec["provenance"]["confidence"] == "amber"     # the computed one, never posted
    assert any(e["action"] == "confirm" and e["label"] == "Share capital"
               and e["confirmed_by"] == CS for e in filing.audit())
    left = filing.questions(generated=False)
    assert q["id"] not in {x["id"] for x in left}
    assert f'id="q-{q["id"]}"' not in filing.c.get("/questions").get_data(as_text=True)

    # Undo brings the question back (and is audited)
    assert 'name="did" value="ShareCapital"' in html       # undo says what it takes back
    r = filing.c.post("/questions/undo", data={"label": "Share capital", "section": "BS",
                                               "did": "ShareCapital"})
    assert f'id="q-{q["id"]}"' in r.get_data(as_text=True)
    assert filing.memory().lookup("Share capital", "BS") is None
    assert any(e["action"] == "remove" and e["confirmed_by"] == CS for e in filing.audit())


def test_not_filed_excludes_the_line(filing):
    r = filing.c.post("/questions/mapping", data={
        "label": "(ii) Others", "section": "BS", "element": questions.NOT_FILED})
    assert "will not be filed" in r.get_data(as_text=True)
    mem = filing.memory()
    assert mem.is_excluded("(ii) Others", "BS") and mem.element_for("(ii) Others", "BS") is None
    assert any(e["action"] == "exclude" and e["confirmed_by"] == CS for e in filing.audit())
    assert "(ii) Others" not in {q.get("label") for q in filing.questions(generated=False)}


def test_review_reads_back_why_a_line_is_not_filed(filing):
    """'Not filed' is a decision, not a disappearance: the reason the CS gave
    is shown on Review (and on Generate, before sign-off). Syeds' cash row was
    excluded because the workbook figure didn't equal the balance sheet."""
    why = "workbook cash 26,636,095 does not equal the balance-sheet cash"
    filing.memory().exclude("(ii) Others", confirmed_by=CS, reason=why, section="BS")
    html = filing.c.get("/review").get_data(as_text=True)
    assert "Not filed" in html and why in html
    from app.routes import _excluded_lines
    from flask import session as flask_session
    with filing.app.test_request_context("/generate"):
        flask_session["cin"], flask_session["fy"] = CIN, FY
        flask_session["nature"] = "standalone"
        shown = _excluded_lines(CIN, FY, filing.memory())
    assert any(x["label"] == "(ii) Others" and x["reason"] == why for x in shown)


def test_an_element_that_cannot_sit_on_the_row_is_refused_with_the_reason(filing):
    for element, reason in (
            ("DateOfBoardMeetingWhenFinalAccountsWereApproved", "not an amount"),
            ("Revenue", "duration element"),              # a P&L flow on a balance-sheet line
            ("TradeReceivables", "debit-balance element"),  # an asset on the liabilities side
            ("NoSuchElementAnywhere", "must resolve in the taxonomy"),
            ("", "must resolve in the taxonomy")):
        r = filing.c.post("/questions/mapping", data={
            "label": "Share capital", "section": "BS", "element": element})
        html = r.get_data(as_text=True)
        assert r.status_code == 200 and "Not saved" in html and reason in html, element
        assert r.headers["HX-Retarget"] == "#st-BS-2"     # shown under the question
        assert "Saved:" not in html
    assert filing.memory().lookup("Share capital", "BS") is None
    assert _for(filing.questions(generated=False), "Share capital")


def test_an_element_already_used_asks_before_adding_the_line_to_it(filing):
    c = filing.c
    c.post("/questions/mapping", data={"label": "Share capital", "section": "BS",
                                       "element": "ShareCapital"})
    r = c.post("/questions/mapping", data={"label": "Owners money", "section": "BS",
                                           "element": "ShareCapital"})
    html = r.get_data(as_text=True)
    assert "already filed for" in html and "Add this line to it" in html
    assert r.headers["HX-Retarget"] == "#st-BS-1"
    assert filing.memory().lookup("Owners money", "BS") is None
    assert c.get("/questions/saved", query_string={
        "label": "Owners money", "section": "BS"}).status_code == 204
    # the CS says yes through Review's own prompt; the question then settles
    c.post("/confirm", data={"label": "Owners money", "section": "BS",
                             "element": "ShareCapital", "combine": "1"})
    r = c.get("/questions/saved", query_string={"label": "Owners money", "section": "BS"})
    assert r.status_code == 200 and "Saved" in r.get_data(as_text=True)
    assert filing.memory().lookup("Owners money", "BS")["combine"] is True


def test_confirm_all_green_confirms_only_the_open_green_lines(filing):
    filing.set_rows(_green("Share capital", "Cash and bank balances", "(ii) Others"))
    mem = filing.memory()                      # an earlier decision on a green line
    mem.exclude("(ii) Others", confirmed_by=CS, section="BS")
    agreed = _by(filing.questions(generated=False), "agreed")
    assert [(q["section"], q["count"]) for q in agreed] == [("BS", 2)]

    r = filing.c.post("/questions/agreed", data={"section": "BS"})
    html = r.get_data(as_text=True)
    assert "2 lines confirmed" in html and "Undo" in html
    mem = filing.memory()
    for label in ("Share capital", "Cash and bank balances"):
        rec = mem.lookup(label, "BS")
        assert rec["provenance"]["confirmed_by"] == CS and rec["provenance"]["source"] == "matcher"
    assert mem.element_for("Owners money", "BS") is None          # amber: still a question
    assert mem.is_excluded("(ii) Others", "BS")                   # not overwritten
    assert all(mem.element_for(r["label"], "PL") is None for r in filing.rows()
               if r["section"] == "PL")
    assert sum(e["action"] == "confirm" for e in filing.audit()) == 2
    assert not _by(filing.questions(generated=False), "agreed")

    # Undo takes back exactly those lines; their one line returns
    labels = ["Share capital", "Cash and bank balances"]
    did = [mem.element_for(x, "BS") for x in labels]
    assert all(f'name="did" value="{d}"' in html for d in did)
    r = filing.c.post("/questions/undo", data={"label": labels, "did": did, "section": "BS"})
    assert 'id="q-green-BS"' in r.get_data(as_text=True)
    mem = filing.memory()
    assert all(mem.element_for(x, "BS") is None for x in labels)
    assert mem.is_excluded("(ii) Others", "BS")


def test_undo_takes_back_only_what_this_page_did(filing):
    """Review found /questions/undo deleting ANY decision for a posted label.
    It removes a line only while the memory still holds exactly what this
    page saved; a decision made or changed elsewhere stays, and says so."""
    mem = filing.memory()
    mem.confirm("Share capital", "ShareCapital", section="BS", confirmed_by="Someone Else")
    mem.exclude("(ii) Others", confirmed_by="Someone Else", section="BS")
    mem.confirm("Owners money", "ReservesAndSurplus", section="BS", confirmed_by=CS)
    for data in ({"label": "Share capital"},                              # says nothing
                 {"label": "Share capital", "did": "Inventories"},        # re-picked since
                 {"label": "Share capital", "did": questions.NOT_FILED},  # was not an exclusion
                 {"label": "(ii) Others", "did": "TradePayables"},        # was not a confirmation
                 {"label": "Owners money", "did": ""}):
        r = filing.c.post("/questions/undo", data={**data, "section": "BS"})
        assert r.status_code == 200 and "was changed since" in r.get_data(as_text=True)
    mem = filing.memory()
    assert mem.element_for("Share capital", "BS") == "ShareCapital"
    assert mem.is_excluded("(ii) Others", "BS")
    assert mem.element_for("Owners money", "BS") == "ReservesAndSurplus"
    assert not any(e["action"] == "remove" for e in filing.audit())
    # exactly what was saved: taken back, each kind
    r = filing.c.post("/questions/undo", data={"label": "(ii) Others", "section": "BS",
                                               "did": questions.NOT_FILED})
    assert "was changed since" not in r.get_data(as_text=True)
    assert not filing.memory().is_excluded("(ii) Others", "BS")
    filing.c.post("/questions/undo", data={"label": ["Owners money", "Share capital"],
                                           "did": ["ReservesAndSurplus", "Inventories"],
                                           "section": "BS"})
    mem = filing.memory()
    assert mem.element_for("Owners money", "BS") is None
    assert mem.element_for("Share capital", "BS") == "ShareCapital"      # the other is left


def test_ticking_carried_details_accepts_only_what_was_offered(filing, monkeypatch):
    pending = [{"key": "company.pan", "group": "company", "label": "PAN",
                "value": "AAAAA0000A", "row": None},
               {"key": "auditors.0.name", "group": "auditors", "label": "Name",
                "value": "An Auditor", "row": 0}]
    calls = []

    def accept(memory, db, last_year_xml, keys, *, confirmed_by, fy):
        calls.append((list(keys), confirmed_by))
        pending[:] = [p for p in pending if p["key"] not in keys]
        return len(keys)
    monkeypatch.setattr(services, "carry_forward_pending",
                        lambda m, db, xml, fy: list(pending), raising=False)
    monkeypatch.setattr(services, "accept_carried", accept, raising=False)

    html = filing.c.get("/questions").get_data(as_text=True)
    assert html.count('data-q="carried"') == 2 and 'type="checkbox"' in html
    assert "An Auditor" in html and "From last year" in html
    assert html.count('id="carried"') == 1                 # where the other pages link to
    assert html.count("Not this year") == 2                # every tick has a way to say no

    r = filing.c.post("/questions/carried", data={"key": ["company.pan", "not.offered"],
                                                  "version": _version(filing.c, "company.pan")})
    assert r.status_code == 200 and "1 detail confirmed" in r.get_data(as_text=True)
    assert calls == [(["company.pan"], CS)]
    assert "HX-Trigger" not in r.headers           # more to tick: no rebuild yet
    assert any(e["action"] == "accept_carried" and e["confirmed_by"] == CS
               and e["label"] == "company.pan" for e in filing.audit())
    assert filing.c.post("/questions/carried",
                         data={"key": "not.offered"}).status_code == 400
    # a tick without the version the page showed (or with another) saves nothing
    for stale in ({}, {"version": "another"}):
        r = filing.c.post("/questions/carried", data={"key": "auditors.0.name", **stale})
        assert r.status_code == 409 and len(calls) == 1
        assert "The details on this page changed — reload it" in r.get_data(as_text=True)
    r = filing.c.post("/questions/carried", data={
        "key": "auditors.0.name", "version": _version(filing.c, "auditors.0.name")})
    assert r.headers["HX-Trigger"] == "q-refresh" and len(calls) == 2
    assert 'data-q="carried"' not in filing.c.get("/questions").get_data(as_text=True)


def test_not_this_year_dismisses_only_what_was_offered(filing, monkeypatch):
    pending = [{"key": "directors::2", "group": "directors", "label": "Directors",
                "value": "Name: A Person", "row": "A Person"},
               {"key": "company::pan", "group": "company", "label": "PAN",
                "value": "AAAAA0000A", "row": None}]
    calls = []

    def dismiss(memory, db, last_year_xml, keys, *, confirmed_by, fy):
        calls.append((list(keys), confirmed_by, fy))
        pending[:] = [p for p in pending if p["key"] not in keys]
        return len(keys)
    monkeypatch.setattr(services, "carry_forward_pending",
                        lambda m, db, xml, fy: list(pending), raising=False)
    monkeypatch.setattr(services, "dismiss_carried", dismiss, raising=False)
    monkeypatch.setattr(services, "accept_carried",
                        lambda *a, **k: pytest.fail("a dismissal accepted something"))

    assert filing.c.post("/questions/carried/dismiss",
                         data={"key": "directors::2"}).status_code == 409 and not calls
    r = filing.c.post("/questions/carried/dismiss",
                      data={"key": ["directors::2", "not::offered"],
                            "version": _version(filing.c, "directors::2")})
    assert r.status_code == 200 and "1 detail from last year" in r.get_data(as_text=True)
    assert calls == [(["directors::2"], CS, FY)]
    assert any(e["action"] == "dismiss_carried" and e["confirmed_by"] == CS
               and e["label"] == "directors::2" for e in filing.audit())
    assert filing.c.post("/questions/carried/dismiss",
                         data={"key": "directors::2"}).status_code == 400
    html = filing.c.get("/questions").get_data(as_text=True)
    assert html.count('data-q="carried"') == 1 and "A Person" not in html


def test_a_generate_decision_is_taken_by_the_generate_handler(filing, monkeypatch):
    """The decision question posts what the Generate screen's button posts."""
    from app import routes as wizard
    seen = {}

    def decide():
        from flask import request
        seen.update(kind=request.form["kind"], label=request.form["label"],
                    exclude=request.form.getlist("exclude"))
        return "the generate page"
    monkeypatch.setattr(wizard, "decide", decide)
    d = {"kind": "remap", "label": "Owners money", "section": "BS",
         "element": "ShareCapital", "exclude": ["Share capital", "(ii) Others"],
         "title": "t", "detail": "d", "button": "b", "resolves": 1}
    q = questions.decision_questions({"decisions": [d]})[0]
    form = {k: v for k, v in q["form"].items()}
    r = filing.c.post("/questions/decision", data=form)
    assert "Saved" in r.get_data(as_text=True) and r.headers["HX-Trigger"] == "q-refresh"
    assert seen == {"kind": "remap", "label": "Owners money",
                    "exclude": ["Share capital", "(ii) Others"]}
    # a derived total already asked as a calculated total is not asked twice
    dd = {"kind": "derived", "element": "Expenses", "title": "t", "detail": "d",
          "button": "b", "resolves": 1}
    assert questions.decision_questions({"decisions": [dd]}, asked={"Expenses"}) == []
    assert len(questions.decision_questions({"decisions": [dd]})) == 1


def test_answers_need_a_filing_in_the_session(tmp_path):
    c = create_app({"APP_DB": os.path.join(str(tmp_path), "app.db"),
                    "CLIENTS_ROOT": os.path.join(str(tmp_path), "clients"),
                    "TESTING": True}).test_client()
    for path in ("/questions/mapping", "/questions/agreed", "/questions/total",
                 "/questions/decision", "/questions/carried",
                 "/questions/carried/dismiss", "/questions/undo"):
        assert c.post(path, data={}).status_code == 403


def test_the_dropdown_offers_only_elements_that_can_sit_on_the_row(db):
    """Seen 11 Nov: a cash-flow working-capital line offered a gratuity-plan
    movement, a share-capital movement and a revaluation as choices — none
    can be confirmed on a cash-flow row (element_fits_row refuses them)."""
    from app.questions import _mapping_question
    from app.services import element_fits_row
    fits = "AdjustmentsForIncreaseDecreaseInOtherCurrentLiabilities"
    misfit = "IncreaseDecreaseInShareCapital"
    assert element_fits_row(db, fits, "CFS") is None and element_fits_row(db, misfit, "CFS")
    row = {"rid": "st-CFS-1", "label": "(Decrease)/Increase in current liabilities",
           "section": "CFS", "proposed_element": fits, "confidence": "amber",
           "candidates": [{"element": fits, "label": "x"}, {"element": misfit, "label": "y"}],
           "sources": {}, "cy_value": "100", "py_value": None}
    offered = [o["element"] for o in _mapping_question(row, db)["answer"]["options"] if o["element"]]
    assert offered == [fits]

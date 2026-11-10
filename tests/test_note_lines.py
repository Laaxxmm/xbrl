"""Note breakdowns (app/note_lines.py): a note that ties to a statement line
is its own Review section, its lines proposed from that line's parts by the
statement pipeline (last year's filing, the AI, firm memory, search) and
filed once the whole note is settled. Synthetic workbook; the AI is a fake
statement mapper — no model is ever called."""

import io
import json
import os
from decimal import Decimal
from types import SimpleNamespace as NS

import openpyxl
import pytest

from app import create_app, note_lines, questions, services
from app.services import generate_from_confirmed, process_filing, rows_to_dicts
from extraction.model import SourceRef
from extraction.notes import NoteLine
from matcher import statement_map
from matcher.memory import ClientMemory

CIN = "U00000KA2000PTC000001"
FY = "2024-25"
CS = "Test CS"
SECTION = "NOTE_OtherExpenses"

BS = (("Equity and liabilities", None, None),
      ("Share capital", 1234567, 1234500),
      ("Assets", None, None),
      ("Cash and bank balances", 1234567, 1234500))
PL = (("Revenue from operations", 2000000, 1800000),
      ("Other expenses", 600000, 500000),
      ("Employee benefits expense", 500050, 400050),
      ("Total expenses", 1100050, 900050))
HEAD = ("Particulars", "31 March 2025", "31 March 2024")
# the note is written in thousands; the statements in rupees
NOTE = (("Other expenses", None, None),
        ("Rent", 100, 80),
        ("Power and fuel", 200, 170),
        ("Insurance", 250, 210),
        ("Audit fees", 50, 40),
        ("Total", 600, 500))
PARTS = {"Rent": "Rent", "Power and fuel": "PowerAndFuel", "Insurance": "Insurance",
         "Audit fees": "PaymentForAuditServices"}


def workbook(note=NOTE) -> io.BytesIO:
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    sheets = [("Balance Sheet", BS), ("Profit and Loss", PL)]
    if note:
        sheets.append(("Notes", (("", None, None),) + tuple(note)))
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for r, row in enumerate((HEAD,) + rows, 1):
            for c, v in enumerate(row, 1):
                ws.cell(r, c, v)
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf


def saved(tmp, name="fs.xlsx", **kw) -> str:
    p = os.path.join(str(tmp), name)
    with open(p, "wb") as fh:
        fh.write(workbook(**kw).read())
    return p


@pytest.fixture(scope="module")
def xlsx(tmp_path_factory):
    return saved(tmp_path_factory.mktemp("wb"))


@pytest.fixture
def mem(tmp_path, db):
    """A client whose statement line is confirmed: the note's parent."""
    m = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    m.confirm("Other expenses", "OtherExpenses", confirmed_by=CS, section="PL")
    return m


class FakeMapper:
    """Stands in for matcher.statement_map.map_statement: answers by caption."""
    def __init__(self, picks=None):
        self.picks, self.calls = picks or {}, []

    def __call__(self, db, section, title, rows, candidates, **kw):
        self.calls.append(NS(section=section, title=title, rows=rows, candidates=candidates))
        return NS(choices={r.index: self.picks.get(r.label) for r in rows},
                  status="ok", model="fake-ai", prompt_hash="h-" + section, error=None)


def notes_of(rows) -> dict:
    return {r.label: r for r in rows if r.note}


def filed(out) -> dict:
    return {(f.element, f.context_id): Decimal(str(f.value)) for f in out["facts"]
            if f.unit_id and not f.is_nil}


def codes(out) -> list:
    return [f.code for f in out["report"].findings]


def confirm_all(mem, but=()):
    for label, element in PARTS.items():
        if label not in but:
            mem.confirm(label, element, confirmed_by=CS, section=SECTION)


# ------------------------------------------------------------------ lines
def test_a_note_tied_to_its_statement_line_is_its_own_section(db, xlsx, mem):
    rows = process_filing(xlsx, db, memory=mem)
    order = [r.section for r in rows]
    assert order.index(SECTION) > max(i for i, s in enumerate(order) if s in ("BS", "PL"))
    got = notes_of(rows)
    assert list(got) == list(PARTS) and {r.section for r in got.values()} == {SECTION}
    # figures in rupees at the unit the tie proves; the note says how it was read
    assert (got["Rent"].cy_value, got["Rent"].py_value) == (100000, 80000)
    assert got["Rent"].note == {"title": "Other expenses", "of": "Other expenses",
                                "of_section": "PL", "parent": "OtherExpenses",
                                "unit": 1000, "reader": "standard", "py": True}
    assert got["Rent"].source == "Notes!B4"
    # candidates: the statement line's calculation descendants, nothing else
    parts = note_lines.parts(db, "OtherExpenses")
    assert parts == {e for e in services._descendants(db, "OtherExpenses")
                     if db.element(e)["period_type"] == "duration"
                     and services.is_numeric(db.element(e)["data_type"])
                     and not db.element(e).get("abstract")}
    for r in got.values():
        assert r.candidates and {c["element"] for c in r.candidates} <= parts
    assert services.statement_family(db, SECTION) == parts
    assert services.element_fits_row(db, "Rent", SECTION) is None
    assert "not a part of" in services.element_fits_row(db, "CashOnHand", SECTION)
    assert "statement line itself" in services.element_fits_row(db, "OtherExpenses", SECTION)


def test_statement_rows_are_unchanged_and_there_are_no_note_rows_without_notes(db, xlsx, tmp_path):
    bare = process_filing(saved(tmp_path, note=None), db)
    assert not [r for r in bare if r.note]
    assert {r.section for r in bare} <= set(services.SECTION_ORDER)
    with_notes = [r for r in process_filing(xlsx, db) if not r.note]
    assert rows_to_dicts(with_notes) == rows_to_dicts(bare)


def test_a_note_that_does_not_tie_gives_no_rows_and_is_said(db, xlsx, mem):
    ref = SourceRef("fs.xlsx", "Notes", "B4")
    off = {"Sundry outgoings": [NoteLine("Rent", Decimal(100), ref, Decimal(80)),
                                NoteLine("Rates", Decimal(77), ref, Decimal(70))]}
    rows = process_filing(saved_copy_without_note(xlsx), db, memory=mem, note_lines=off)
    assert not [r for r in rows if r.note]
    confirm_all(mem)
    out = generate_from_confirmed(saved_copy_without_note(xlsx), FY, CIN, mem, db,
                                  note_lines=off)
    said = [f.message for f in out["report"].findings if f.code == "NOTE_BREAKDOWN_NOT_TIED"]
    assert len(said) == 1 and "Sundry outgoings" in said[0]
    assert ("Rent", "D_CY") not in filed(out)


def saved_copy_without_note(xlsx) -> str:
    p = os.path.join(os.path.dirname(xlsx), "bare.xlsx")
    if not os.path.exists(p):
        with open(p, "wb") as fh:
            fh.write(workbook(note=None).read())
    return p


def test_the_layout_reads_lines_win_and_a_line_takes_one_note(db, xlsx, mem):
    ref = lambda r: SourceRef("fs.xlsx", "Notes 2", f"C{r}")
    laid = {"Other Expenses :": [NoteLine("Rent paid", Decimal(300000), ref(5), Decimal(250000)),
                                 NoteLine("Electricity", Decimal(300000), ref(6), Decimal(250000)),
                                 NoteLine("Nothing this year or last", Decimal(0), ref(7), Decimal(0))]}
    got = notes_of(process_filing(xlsx, db, memory=mem, note_lines=laid))
    assert list(got) == ["Rent paid", "Electricity"]          # nil in both years: no row
    assert got["Rent paid"].note["reader"] == "layout" and got["Rent paid"].note["unit"] == 1
    assert got["Rent paid"].note["title"] == "Other Expenses :"


def test_a_previous_year_column_that_does_not_tie_is_not_offered(db, tmp_path, mem):
    note = NOTE[:1] + (("Rent", 100, 80), ("Power and fuel", 200, 170),
                       ("Insurance", 250, 999), ("Audit fees", 50, 40), ("Total", 600, 1289))
    p = saved(tmp_path, note=note)
    got = notes_of(process_filing(p, db, memory=mem))
    assert got["Rent"].note["py"] is False and got["Rent"].py_value is None
    confirm_all(mem)
    out = generate_from_confirmed(p, FY, CIN, mem, db)
    assert filed(out)[("Rent", "D_CY")] == 100000 and ("Rent", "D_PY") not in filed(out)
    assert "NOTE_PRIOR_YEAR_NOT_FILED" in codes(out)
    # … and no sub-total is made up for the year the note does not file
    assert filed(out)[("PaymentsToAuditor", "D_CY")] == 50000
    assert ("PaymentsToAuditor", "D_PY") not in filed(out)


# -------------------------------------------- which note, which line (review)
PARENT = "OtherCurrentAssets"                 # an instant element with several parts


def _tie(db, tmp_path, lines, layout, elements=None):
    from extraction.model import LineItem
    ref = lambda c: SourceRef("fs.xlsx", "Balance Sheet", c)
    items = [LineItem(lab, "BS", Decimal(cy), Decimal(py) if py else None, ref(f"B{r}"), row=r)
             for r, (lab, cy, py) in enumerate(lines, 2)]
    tied, untied, _ = note_lines.tie_notes(saved(tmp_path, note=None), db, items,
                                           elements or [PARENT] * len(items), layout)
    return [(t.title, items[t.index].label, t.unit) for t in tied], \
        {u["title"]: u["why"] for u in untied}


def _note(*lines, sheet="Notes"):
    return [NoteLine(lab, Decimal(str(v)), SourceRef("fs.xlsx", sheet, f"C{r}"), None)
            for r, (lab, v) in enumerate(lines, 3)]


def _part_caption(db, n=0) -> str:
    """A caption that reads exactly like one of PARENT's parts."""
    return services._std_label(db, sorted(note_lines.parts(db, PARENT))[n])


def test_a_note_named_like_no_line_never_ties_by_a_coincidence_of_figures(db, tmp_path):
    """Review probe: "Rates and taxes" (0.70 + 0.53 lakh) is within 1% of the
    inventories figure at lakhs. Even with lakhs established on its sheet by
    a note that ties by name, and the figure "exact" to the two decimals it
    prints, none of its lines is a part of that line: not a note of it."""
    lines = (("Trade receivables", 500000, 400000), ("Inventories", 123400, None))
    layout = {"Trade receivables": _note(("Secured", 1), ("Unsecured", 4)),
              "Rates and taxes": _note(("Municipal", "0.70"), ("Professional", "0.53"))}
    tied, untied = _tie(db, tmp_path, lines, layout)
    assert tied == [("Trade receivables", "Trade receivables", 100000)]
    assert "none of its lines reads like a part" in untied["Rates and taxes"]


def test_names_are_resolved_before_figures_and_the_named_note_keeps_its_line(db, tmp_path):
    """Review probe: an ageing table that ties exactly, listed first, must
    not take the line from the note titled like it."""
    lines = (("Trade receivables", 500000, 400000), ("Inventories", 123400, None))
    layout = {"Ageing of trade receivables": _note(("Under six months", 300000),
                                                   ("Over six months", 200000)),
              "Trade receivables": _note(("Secured", 100000), ("Unsecured", 400000))}
    tied, untied = _tie(db, tmp_path, lines, layout)
    assert tied == [("Trade receivables", "Trade receivables", 1)]
    assert list(untied) == ["Ageing of trade receivables"]
    # two notes named like one line: the one whose lines read like its parts
    layout = {"Trade receivables": _note(("Under six months", 300000), ("Over six months", 200000)),
              "Trade Receivables :": _note((_part_caption(db), 100000), ("Unsecured", 400000))}
    tied, untied = _tie(db, tmp_path, lines, layout)
    assert tied == [("Trade Receivables :", "Trade receivables", 1)]
    assert untied == {"Trade receivables":
                      "another note already breaks down the line it is named after"}


def test_an_unnamed_layout_note_ties_only_exactly_at_an_established_unit(db, tmp_path):
    lines = (("Sundry assets", 500000, None), ("Stock", 123400, None))
    good = lambda a, b, **kw: {"Other assets": _note((_part_caption(db), a), ("Rest", b), **kw)}
    assert _tie(db, tmp_path, lines, good(300000, 200000))[0] == [
        ("Other assets", "Sundry assets", 1)]
    # two rupees off: a named tie would allow it, an unnamed one does not
    assert _tie(db, tmp_path, lines, good(300002, 200000))[0] == []
    # in thousands, and nothing on its sheet establishes thousands: no tie …
    assert _tie(db, tmp_path, lines, good(300, 200))[0] == []
    # … a note of the same sheet that ties by name does establish it
    named = {"Stock": _note(("Raw material", "123.4")), **good(300, 200)}
    assert _tie(db, tmp_path, lines, named)[0] == [("Stock", "Stock", 1000),
                                                   ("Other assets", "Sundry assets", 1000)]
    # … but not a note of another sheet
    named = {"Stock": _note(("Raw material", "123.4"), sheet="Notes 2"), **good(300, 200)}
    assert _tie(db, tmp_path, lines, named)[0] == [("Stock", "Stock", 1000)]
    # two lines showing the figure: which one is it? neither
    twice = (("Sundry assets", 500000, None), ("Other things", 500000, None))
    tied, untied = _tie(db, tmp_path, twice, good(300000, 200000))
    assert tied == [] and "more than one statement line" in untied["Other assets"]


# --------------------------------------------------------------- proposals
AI = {"Other expenses": "OtherExpenses", **PARTS}


def test_sources_and_the_green_rule_are_the_statements_own(db, xlsx):
    # the AI alone: proposed, amber
    ai = FakeMapper(AI)
    got = notes_of(process_filing(xlsx, db, statement_mapper=ai))
    assert got["Audit fees"].proposed_element == "PaymentForAuditServices"
    assert got["Audit fees"].sources["ai"] == "PaymentForAuditServices"
    assert {r.confidence for r in got.values()} == {"amber"}
    assert got["Rent"].model == "fake-ai" and got["Rent"].prompt_hash == "h-NOTES_PL"
    # … with last year's filing naming the same single element: green
    prior = {80000: {"Rent"}, 500000: {"OtherExpenses"}}
    both = notes_of(process_filing(xlsx, db, statement_mapper=ai, prior_map=prior))
    assert both["Rent"].confidence == "green" and both["Rent"].proposed_element == "Rent"
    assert both["Rent"].sources["last_year"] == ["Rent"]
    assert both["Insurance"].confidence == "amber"
    # last year's filing alone: proposed, amber
    alone = notes_of(process_filing(xlsx, db, prior_map={210000: {"Insurance"}},
                                    statement_mapper=FakeMapper({"Other expenses": "OtherExpenses"})))
    assert alone["Insurance"].proposed_element == "Insurance"
    assert alone["Insurance"].confidence == "amber"
    # the AI disagreeing with last year's filing blocks the green
    wrong = FakeMapper({**AI, "Rent": "Insurance"})
    split = notes_of(process_filing(xlsx, db, statement_mapper=wrong, prior_map=prior))
    assert split["Rent"].proposed_element == "Rent" and split["Rent"].confidence == "amber"
    assert any("the AI chose Insurance instead" in x for x in split["Rent"].reasons)
    # an element of another statement line carrying the same figure is no answer
    stray = notes_of(process_filing(xlsx, db, prior_map={80000: {"CashOnHand", "OtherExpenses"}},
                                    statement_mapper=FakeMapper({"Other expenses": "OtherExpenses"})))
    assert "last_year" not in stray["Rent"].sources


def test_offline_the_closest_part_by_name_is_proposed_and_never_green(db, xlsx, mem):
    got = notes_of(process_filing(xlsx, db, memory=mem))
    assert got["Rent"].proposed_element == "Rent" and got["Rent"].confidence == "amber"
    assert got["Rent"].sources == {"search": "Rent"}
    assert got["Audit fees"].proposed_element is None and got["Audit fees"].confidence == "red"
    assert "mark it not filed" in got["Audit fees"].hint


def test_firm_memory_backs_a_note_line_like_a_statement_line(db, xlsx, tmp_path):
    root = str(tmp_path / "clients")
    for cin in ("U00000KA2000PTC000002", "U00000KA2000PTC000003"):
        other = ClientMemory(cin, clients_root=root, db=db)
        other.confirm("Audit fees", "PaymentForAuditServices", confirmed_by=CS,
                      source="manual", section=SECTION)
    mine = ClientMemory(CIN, clients_root=root, db=db)
    mine.confirm("Other expenses", "OtherExpenses", confirmed_by=CS, section="PL")
    r = notes_of(process_filing(xlsx, db, memory=mine))["Audit fees"]
    assert r.proposed_element == "PaymentForAuditServices" and r.confidence == "amber"
    assert r.sources["firm"] == {"element": "PaymentForAuditServices", "clients": 2}
    ai = FakeMapper(AI)
    r = notes_of(process_filing(xlsx, db, memory=mine, statement_mapper=ai))["Audit fees"]
    assert r.confidence == "green"


def test_one_ai_call_for_a_statements_notes_and_no_figure_in_it(db, xlsx):
    ai = FakeMapper({**AI, "Insurance": "CashOnHand"})       # not a part of the line
    got = notes_of(process_filing(xlsx, db, statement_mapper=ai))
    assert "ai" not in got["Insurance"].sources              # rule 3: dropped
    assert [c.section for c in ai.calls] == ["BS", "PL", "NOTES_PL"]
    call = ai.calls[-1]
    assert call.candidates == sorted(note_lines.parts(db, "OtherExpenses"))
    assert [(r.label, r.heading) for r in call.rows] == [(k, "Other expenses") for k in PARTS]
    assert all(set(vars(r)) == {"index", "label", "heading", "side"} for r in call.rows)
    prompt = statement_map._render(db, call.title, call.rows, call.candidates)
    assert call.title == "Notes to the Statement of Profit & Loss"
    asked = prompt.split("Rows (in statement order):")[1]     # past the numbered candidates
    said = "".join(line.split(":", 1)[1] for line in asked.strip().splitlines())
    assert "Insurance" in said and not any(ch.isdigit() for ch in said)


# ------------------------------------------------------------------ filing
def test_confirmed_parts_are_filed_both_years_at_the_notes_unit(db, xlsx, mem):
    confirm_all(mem)
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    got = filed(out)
    for element, cy, py in (("Rent", 100000, 80000), ("PowerAndFuel", 200000, 170000),
                            ("Insurance", 250000, 210000),
                            ("PaymentForAuditServices", 50000, 40000)):
        assert (got[(element, "D_CY")], got[(element, "D_PY")]) == (cy, py)
    # the level between the part and the statement line, so each level adds up
    assert (got[("PaymentsToAuditor", "D_CY")], got[("PaymentsToAuditor", "D_PY")]) == (50000, 40000)
    assert "NOTE_SUBTOTAL_ADDED" in codes(out) and "NOTE_BREAKDOWN_OPEN" not in codes(out)
    assert not [f for f in out["report"].findings
                if f.code.startswith("CALC_") and f.element in ("OtherExpenses", "PaymentsToAuditor")]
    # every one a real, dimension-less fact of the instance
    assert out["xml"].count(b"PaymentForAuditServices") >= 2


def test_nothing_of_a_note_is_filed_while_a_line_is_open(db, xlsx, mem):
    confirm_all(mem, but=("Insurance",))
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    assert not {e for e, _ in filed(out)} & set(PARTS.values())
    said = [f.message for f in out["report"].findings if f.code == "NOTE_BREAKDOWN_OPEN"]
    assert len(said) == 1 and "“Other expenses” (1 of 4)" in said[0]
    assert all(f.severity.value == "warning" for f in out["report"].findings
               if f.code.startswith("NOTE_BREAKDOWN"))


def test_parts_that_do_not_add_up_show_the_calculation_finding(db, xlsx, mem):
    confirm_all(mem, but=("Insurance",))
    mem.exclude("Insurance", confirmed_by=CS, section=SECTION)        # "Not filed"
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    got = filed(out)
    assert got[("Rent", "D_CY")] == 100000 and ("Insurance", "D_CY") not in got
    rollup = [f for f in out["report"].errors
              if f.code == "CALC_ROLLUP" and f.element == "OtherExpenses"]
    assert {f.context_id for f in rollup} == {"D_CY", "D_PY"}


def test_lines_of_one_element_are_added_and_a_repeated_total_is_not_filed_twice(db, xlsx, mem):
    confirm_all(mem, but=("Power and fuel", "Audit fees"))
    mem.confirm("Power and fuel", "Rent", confirmed_by=CS, section=SECTION)
    # an older confirmation of a line as the statement line's own element
    mem.confirm("Audit fees", "OtherExpenses", confirmed_by=CS, section=SECTION)
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    got = filed(out)
    assert (got[("Rent", "D_CY")], got[("Rent", "D_PY")]) == (300000, 250000)
    assert any(f.code == "NOTE_LINES_COMBINED" and "'Rent' + 'Power and fuel'" in f.message
               for f in out["report"].findings)
    assert got[("OtherExpenses", "D_CY")] == 600000                 # the statement's figure
    assert sum(1 for f in out["facts"]
               if (f.element, f.context_id) == ("OtherExpenses", "D_CY")) == 1


def test_a_line_confirmed_as_the_total_of_another_lines_part_is_said(db, xlsx, mem):
    confirm_all(mem, but=("Insurance",))
    mem.confirm("Insurance", "PaymentsToAuditor", confirmed_by=CS, section=SECTION)
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    said = [f.message for f in out["report"].findings if f.code == "NOTE_PART_OVER_PARTS"]
    assert len(said) == 1 and "'Insurance' is confirmed as PaymentsToAuditor" in said[0]
    assert "PaymentForAuditServices" in said[0]
    # nothing is hidden: the figures are filed as confirmed, and the check fails
    assert filed(out)[("PaymentsToAuditor", "D_CY")] == 250000
    assert any(f.code == "CALC_ROLLUP" and f.element == "PaymentsToAuditor"
               for f in out["report"].errors)


def test_a_part_the_statements_already_file_is_not_filed_again(db, tmp_path):
    """The P&L prints rent on its own line too: the note's figure never
    becomes a second Rent fact."""
    pl = PL[:2] + (("Rent", 100000, 80000),) + PL[2:]
    wb = openpyxl.load_workbook(workbook())
    ws = wb["Profit and Loss"]
    for r, row in enumerate((HEAD,) + pl, 1):
        for c, v in enumerate(row, 1):
            ws.cell(r, c, v)
    p = os.path.join(str(tmp_path), "fs.xlsx"); wb.save(p)
    m = ClientMemory(CIN, clients_root=str(tmp_path / "clients"), db=db)
    m.confirm("Other expenses", "OtherExpenses", confirmed_by=CS, section="PL")
    m.confirm("Rent", "Rent", confirmed_by=CS, section="PL")
    confirm_all(m)
    out = generate_from_confirmed(p, FY, CIN, m, db)
    assert sum(1 for f in out["facts"] if (f.element, f.context_id) == ("Rent", "D_CY")) == 1
    assert filed(out)[("PowerAndFuel", "D_CY")] == 200000


# ------------------------------------------------------------------ wizard
class Filing:
    def __init__(self, tmp):
        self.app = create_app({"APP_DB": os.path.join(str(tmp), "app.db"),
                               "CLIENTS_ROOT": os.path.join(str(tmp), "clients"),
                               "TESTING": True})
        self.c = self.app.test_client()
        self.dir = os.path.join(self.app.config["CLIENTS_ROOT"], CIN, "filings", FY)
        assert self.c.post("/start", data={
            "cs_name": CS, "cin": CIN, "name": "Example Private Limited",
            "fy": FY, "taxonomy": "C&I"}).status_code == 302
        self.c.post("/upload", content_type="multipart/form-data",
                    data={"financials": (workbook(), "fs.xlsx")})
        assert self.c.post("/process").headers["Location"].endswith("/review")

    def memory(self):
        return ClientMemory(CIN, clients_root=self.app.config["CLIENTS_ROOT"],
                            db=self.app.taxonomy)

    def page(self, url):
        r = self.c.get(url)
        assert r.status_code == 200, (url, r.status_code)
        return " ".join(r.get_data(as_text=True).split())

    def rows(self):
        with open(os.path.join(self.dir, "review.json")) as fh:
            return json.load(fh)


def test_note_rows_are_on_review_and_questions_and_confirm_through_the_same_handlers(tmp_path):
    f = Filing(tmp_path)
    assert [r["label"] for r in f.rows() if r.get("note")] == list(PARTS)
    review = f.page("/review")
    assert f'id="section-{SECTION}"' in review
    assert "Note — breakdown of Other expenses" in review
    assert "breaks down “Other expenses” (Statement of Profit &amp; Loss)" in review
    assert "units of 1,000" in review
    # the Questions page asks each open line, and Generate does not wait for them
    qs = [q for q in questions.mapping_questions(
        questions.overlay(f.rows(), f.memory()), f.app.taxonomy) if q.get("section") == SECTION]
    assert [q["label"] for q in qs] == list(PARTS)
    assert not any(q["blocking"] for q in qs)
    assert qs[0]["group"] == "Note — breakdown of Other expenses"
    assert "Which part of “Other expenses” is “Rent”" in f.page("/questions")
    # an answer runs Review's own confirm / exclude handlers
    post = lambda label, element: f.c.post("/questions/mapping", data={
        "label": label, "section": SECTION, "element": element})
    assert "will be filed as" in post("Rent", "Rent").get_data(as_text=True)
    assert f.memory().element_for("Rent", SECTION) == "Rent"
    refused = post("Insurance", "CashOnHand").get_data(as_text=True)
    assert "not a part of" in refused and f.memory().element_for("Insurance", SECTION) is None
    assert "will not be filed" in post("Insurance", questions.NOT_FILED).get_data(as_text=True)
    assert f.memory().is_excluded("Insurance", SECTION)
    # Review's own row form, and its search box, stay inside the note's parts
    r = f.c.post("/confirm", data={"label": "Power and fuel", "section": SECTION,
                                   "element": "PowerAndFuel"})
    assert r.status_code == 200 and f.memory().element_for("Power and fuel", SECTION) == "PowerAndFuel"
    found = f.c.get(f"/search?q=audit&rid=st-{SECTION}-4&label=Audit+fees").get_data(as_text=True)
    assert "PaymentForAuditServices" in found
    parts = note_lines.parts(f.app.taxonomy, "OtherExpenses")
    import re
    assert set(re.findall(r'name="element" value="([^"]+)"', found)) <= parts
    # the statement line re-picked as another element: the note's rows are stale, and say so
    f.memory().confirm("Other expenses", "EmployeeBenefitExpense", confirmed_by=CS, section="PL")
    assert "run Process again" in f.page("/review")


# ------------------------------------------------------------ review round
def _statement_side(xlsx, db, mem):
    items = services.statement_items(xlsx, db)
    labels = services.review_labels(items)
    return items, labels, [mem.element_for(lab, li.section) for li, lab in zip(items, labels)]


def test_a_clash_with_a_figure_already_filed_is_said_for_both_years(db, xlsx, tmp_path, mem):
    from engine.facts import Fact
    from validators.model import Severity
    confirm_all(mem)
    items, labels, confirmed = _statement_side(xlsx, db, mem)
    # a figure the tool itself filed (a calculated total, a schedule): an error
    there = [Fact("Rent", "D_CY", "90000", "INR", "-3"), Fact("Rent", "D_PY", "70000", "INR", "-3"),
             Fact("Insurance", "D_CY", None, "INR", "-3"),            # no value: no crash
             Fact("PowerAndFuel", "D_CY", "200400", "INR", "-3")]     # same within rounding
    new, issues = note_lines.confirmed_facts(xlsx, db, mem, items, labels, confirmed, {}, there)
    clash = [(m, s) for c, m, s in issues if c == "NOTE_PART_ALREADY_FILED"]
    assert [s for _, s in clash] == [Severity.ERROR, Severity.ERROR]
    assert "(this year)" in clash[0][0] and "(last year)" in clash[1][0]
    assert all("a total the tool calculated or a note schedule" in m for m, _ in clash)
    again = {(f.element, f.context_id) for f in new}
    assert not again & {("Rent", "D_CY"), ("Rent", "D_PY"), ("Insurance", "D_CY"),
                        ("PowerAndFuel", "D_CY")}
    assert ("Insurance", "D_PY") in again
    # a statement line the CS confirmed: that decision stands — a warning
    pl = PL[:2] + (("Rent", 90000, 70000),) + PL[2:]
    wb = openpyxl.load_workbook(workbook())
    for r, row in enumerate((HEAD,) + pl, 1):
        for c, v in enumerate(row, 1):
            wb["Profit and Loss"].cell(r, c, v)
    p = os.path.join(str(tmp_path), "clash.xlsx"); wb.save(p)
    mem.confirm("Rent", "Rent", confirmed_by=CS, section="PL")
    out = generate_from_confirmed(p, FY, CIN, mem, db)
    clash = [f for f in out["report"].findings if f.code == "NOTE_PART_ALREADY_FILED"]
    assert [f.severity for f in clash] == [Severity.WARNING, Severity.WARNING]
    assert all("the statement line ‘Rent’, which you confirmed" in f.message for f in clash)
    assert filed(out)[("Rent", "D_CY")] == 90000


def test_a_confirmed_note_whose_statement_line_stops_being_filed_is_said(db, xlsx, mem):
    confirm_all(mem)
    mem.exclude("Other expenses", confirmed_by=CS, section="PL")
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    said = [f.message for f in out["report"].findings if f.code == "NOTE_BREAKDOWN_DROPPED"]
    assert len(said) == 1 and "4 of its lines" in said[0] and "is marked not filed" in said[0]
    assert ("Rent", "D_CY") not in filed(out)
    mem.confirm("Other expenses", "CashOnHand", confirmed_by=CS, section="PL")   # cannot carry it
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    said = [f.message for f in out["report"].findings if f.code == "NOTE_BREAKDOWN_DROPPED"]
    assert len(said) == 1 and "is now confirmed as CashOnHand, which cannot carry" in said[0]


def test_a_failure_in_the_notes_never_costs_the_statements(db, xlsx, tmp_path, mem, monkeypatch):
    confirm_all(mem)
    bare = saved(tmp_path, note=None)
    without = generate_from_confirmed(bare, FY, CIN, mem, db)

    def boom(*a, **k):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(note_lines, "tie_notes", boom)
    said = {}
    rows = process_filing(xlsx, db, memory=mem, note_report=said)
    assert said == {"error": "RuntimeError"}
    assert rows_to_dicts(rows) == rows_to_dicts(process_filing(bare, db, memory=mem))
    out = generate_from_confirmed(xlsx, FY, CIN, mem, db)
    failed = [f for f in out["report"].findings if f.code == "NOTE_BREAKDOWN_FAILED"]
    assert len(failed) == 1 and "RuntimeError" in failed[0].message
    assert failed[0].severity.value == "warning"
    key = lambda o: sorted((f.element, f.context_id, str(f.value)) for f in o["facts"])
    assert key(out) == key(without)


def test_every_note_finding_has_its_plain_words():
    import inspect
    import re
    used = set(re.findall(r'"(NOTE_[A-Z_]+)"', inspect.getsource(note_lines)))
    assert len(used) >= 10 and used <= set(services.FRIENDLY_ERRORS)
    assert all(services.FRIENDLY_ERRORS[c]["what"] and services.FRIENDLY_ERRORS[c]["fix"]
               for c in used)


def test_review_says_which_notes_could_not_be_matched(tmp_path, monkeypatch):
    ref = SourceRef("fs.xlsx", "Notes", "B4")
    off = {"Sundry outgoings": [NoteLine("Rent", Decimal(100), ref, Decimal(80)),
                                NoteLine("Rates", Decimal(77), ref, Decimal(70))]}
    monkeypatch.setattr("app.routes._note_lines", lambda cin, fy: off)
    f = Filing(tmp_path)
    review = f.page("/review")
    assert "1 note could not be matched to a statement line" in review
    assert "“Sundry outgoings”" in review
    assert review.index('id="notes-unmatched"') < review.index(f'id="section-{SECTION}"')
    assert review.index('id="section-PL"') < review.index('id="notes-unmatched"')

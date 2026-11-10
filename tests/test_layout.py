"""Layout reader (extraction/layout.py) — offline, the layout supplied through
decide_fn. Synthetic workbooks only: no client name or figure lives here."""

import json
import logging
from decimal import Decimal
from types import SimpleNamespace

import openpyxl
import pytest

from extraction import layout_ai
from extraction.excel import extract_statements
from extraction.layout import (describe_workbook, flatten_notes, mask_text, read_layout,
                               read_notes, read_statements, rule_notes, to_standard_workbook,
                               verify, compare_with_rules)
from extraction.notes import (InventoriesNote, NoteLine, PPEAssetClass, ReservesNote,
                              ShareCapitalNote, Shareholder)
from extraction.template import TEMPLATE_VERSION, template_version


def _grid(ws, rows):
    for r, vals in rows.items():
        for c, v in enumerate(vals, 1):
            if v not in ("", None):
                ws.cell(r, c, v)


def cols(spec, block=None):
    """'A:caption B:note_ref C:cy' -> the tool's column list."""
    out = [{"col": p.split(":")[0], "role": p.split(":")[1]} for p in spec.split()]
    return [dict(c, block=block) for c in out] if block else out


def rows(**roles):
    return [{"row": r, "role": role} for role, rs in roles.items()
            for r in (rs if isinstance(rs, (list, tuple)) else [rs])]


def laid(path, answer, **kw):
    return read_layout(str(path), decide_fn=lambda prompt: answer, **kw)


def read_all(path, answer, overrides=None):
    lay = laid(path, answer)
    st, notes = read_statements(str(path), lay), read_notes(str(path), lay)
    return lay, st, notes, verify(str(path), lay, st, notes, overrides)


def codes(findings, *severities):
    return sorted(f["code"] for f in findings if not severities or f["severity"] in severities)


def lines(result, section=None):
    return [(li.section, li.label, li.cy_value, li.py_value,
             li.cy_source.cell if li.cy_source else None,
             li.py_source.cell if li.py_source else None, li.note_ref)
            for li in result.line_items if section in (None, li.section)]


# ---------------------------------------------------------------- the workbook
BS_ROWS = {
    1: ("Some Company Private Limited",),
    2: ("CIN: U12345KA2015PTC012345", "", "", "Amount in Rs."),
    3: ("Particulars", "Note", "31 March 2025", "31 March 2024"),
    4: ("EQUITY AND LIABILITIES",),
    5: ("Share capital", 3, 500000, 500000),
    6: ("Reserves and surplus", 4, 345600, 245100),
    7: ("Long-term borrowings", 5, 210300, 180200),
    8: ("Trade payables", "", 94100, 74700),
    9: ("TOTAL", "", 1150000, 1000000),
    10: ("ASSETS",),
    11: ("Tangible assets", 6, 613000, 558000),
    12: ("Inventories", 7, 236700, 201500),
    13: ("Cash and cash equivalents", "", 300300, 240500),
    14: ("TOTAL", "", 1150000, 1000000)}
PL_ROWS = {
    1: ("Particulars", "31 March 2025", "31 March 2024"),
    2: ("Revenue from operations", 900400, 800300),
    3: ("Other income", 20100, 10200),
    4: ("Total income", 920500, 810500),
    5: ("Employee benefits expense", 400200, 380100),
    6: ("Other expenses", 419800, 350200),
    7: ("Total expenses", 820000, 730300),
    8: ("Profit before tax", 100500, 80200)}
NOTE_ROWS = {            # titles in A, line captions indented into B
    1: ("", "Particulars", "", "31.03.2025", "31.03.2024"),
    3: ("Share Capital",),
    4: ("Authorised :",),
    5: ("", "(2024 : 60,000) Equity shares of Rs. 10 each", "", 600000, 600000),
    6: ("Issued, Subscribed & Paid-Up :",),
    7: ("", "(2024 : 50,000) Equity shares of Rs. 10 each", "", 500000, 500000),
    9: ("Reserves and Surplus :",),
    10: ("General Reserve :",),
    11: ("", "General Reserve as per last Balance Sheet", "", 40000, 30000),
    12: ("", "Add: Transferred from Profit & Loss Account", "", 10000, 10000),
    13: ("", "Closing balance", "", 50000, 40000),
    14: ("Profit & Loss Account :",),
    15: ("", "Opening balance", "", 205100, 134900),
    16: ("", "Add : Profit / (Loss) for the year", "", 100500, 80200),
    17: ("", "Transferred to :",),
    18: ("", "- General reserve", "", 10000, 10000),
    19: ("", "Closing balance", "", 295600, 205100),
    20: ("", "Total", "", 345600, 245100),
    22: ("Inventories",),
    23: ("", "Raw materials", "", 136700, 101500),
    24: ("", "Finished goods", "", 100000, 100000),
    25: ("", "Total", "", 236700, 201500),
    27: ("Long-term borrowings",),
    28: ("Term loan from bank", "", "", 150300, 120200),
    29: ("Loans from directors", "", "", 60000, 60000),
    30: ("Total", "", "", 210300, 180200),
    33: ("", "Name of the Share holders", "", "As at 31st March, 2025", "", "As at 31st March, 2024"),
    34: ("", "", "", "No. of Shares held", "% Holding", "No. of Shares held", "% Holding"),
    35: ("", "A Kumar", "", 30000, 0.6, 30000, 0.6),
    36: ("", "B Rao", "", 17500, 0.35, 17500, 0.35),
    37: ("", "C Das", "", 2500, 0.05, 2500, 0.05),
    38: ("", "", "", 50000, 1, 50000, 1)}
FA_ROWS = {              # Roman-numbered classes, banded headings
    3: ("Sch : Property, Plant and Equipment",),
    5: ("", "COST", "", "", "", "DEPRECIATION", "", "", "NET BLOCK"),
    6: ("Description", "As on 1st April 2024", "Additions", "Deductions", "As on 31st March 2025",
        "As on 1st April 2024", "for the year", "Upto 31st March 2025", "As at 31st March 2025",
        "As at 31st March 2024"),
    8: ("I. TANGIBLE ASSETS",),
    9: ("I) Computer", 300000, 55000, 0, 355000, 100000, 42000, 142000, 213000, 200000),
    10: ("II) Vehicle", 500000, 100000, 0, 600000, 142000, 58000, 200000, 400000, 358000),
    11: ("Total", 800000, 155000, 0, 955000, 242000, 100000, 342000, 613000, 558000),
    13: ("II. INTANGIBLE ASSETS",),
    14: ("I) Software", 9000, 0, 0, 9000, 4000, 1000, 5000, 4000, 5000)}

ANSWER = {
    "sheets": [{"sheet": 1, "role": "statement"}, {"sheet": 2, "role": "statement"},
               {"sheet": 3, "role": "notes"}, {"sheet": 4, "role": "notes"}],
    "statements": [
        {"kind": "balance_sheet", "sheet": 1, "header_row": 3, "first_row": 4, "last_row": 14,
         "unit": "rupees", "unit_cell": "D2", "columns": cols("A:caption B:note_ref C:cy D:py"),
         "rows": rows(total_liabilities=9, total_assets=14)},
        {"kind": "profit_and_loss", "sheet": 2, "header_row": 1, "first_row": 2, "last_row": 8,
         "unit": "unknown", "columns": cols("A:caption B:cy C:py")}],
    "notes": [
        {"kind": "share_capital", "title": "Share Capital", "sheet": 3, "title_cell": "A3",
         "first_row": 4, "last_row": 7, "statement_row": 5, "columns": cols("B:caption D:cy E:py"),
         "rows": rows(authorised=5, issued=7)},
        {"kind": "reserves_and_surplus", "title": "Reserves and Surplus", "sheet": 3,
         "title_cell": "A9", "first_row": 10, "last_row": 20, "statement_row": 6,
         "columns": cols("B:caption D:cy E:py"),
         "rows": rows(component=[10, 14], opening=[11, 15], addition=12, closing=[13, 19],
                      profit=16, transfer_to_general_reserve=18, total=20)},
        {"kind": "inventories", "title": "Inventories", "sheet": 3, "title_cell": "A22",
         "first_row": 23, "last_row": 25, "statement_row": 12,
         "columns": cols("B:caption D:cy E:py"), "rows": rows(total=25)},
        {"kind": "long_term_borrowings", "title": "Long-term borrowings", "sheet": 3,
         "title_cell": "A27", "first_row": 28, "last_row": 30, "statement_row": 7,
         "columns": cols("B:caption D:cy E:py"), "rows": rows(total=30)},
        {"kind": "shareholders", "title": "Name of the Share holders", "sheet": 3,
         "first_row": 35, "last_row": 38,
         "columns": cols("B:caption D:shares E:percent F:ignore G:ignore"), "rows": rows(total=38)},
        {"kind": "fixed_assets", "title": "Property, Plant and Equipment", "sheet": 4,
         "title_cell": "A3", "header_row": 6, "first_row": 9, "last_row": 11, "statement_row": 11,
         "columns": cols("A:caption B:gross_opening C:additions D:disposals E:gross_closing "
                         "F:accumulated_opening G:charge_for_year H:accumulated_closing I:net J:net"),
         "rows": rows(total=11)}]}


def build(tmp_path, name="book.xlsx", **changes):
    """The composite workbook: statements on unnamed sheets, notes with
    indented captions, a banded fixed-assets schedule. changes = {sheet:
    {cell: value}} applied on top."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, grid in (("Sheet1", BS_ROWS), ("Sheet2", PL_ROWS), ("Notes", NOTE_ROWS), ("FA", FA_ROWS)):
        _grid(wb.create_sheet(title), grid)
    for title, cells in changes.items():
        for ref, v in cells.items():
            wb[title][ref] = v
    p = tmp_path / name
    wb.save(p)
    return str(p)


def answer(**patch):
    """ANSWER with one region replaced: answer(BS={...}) / answer(reserves_and_surplus={...})."""
    a = json.loads(json.dumps(ANSWER))
    for key, fields in patch.items():
        kind = {"BS": "balance_sheet", "PL": "profit_and_loss"}.get(key, key)
        for reg in a["statements"] + a["notes"]:
            if reg["kind"] == kind:
                reg.update(fields)
    return a


# ---------------------------------------------------------------- describe
def test_description_carries_no_figure(tmp_path):
    p = build(tmp_path, Notes={"B40": "1,00,000 equity shares of Rs. 10 each fully paid 2500000",
                               "B41": 2025, "B42": 0, "B43": "7,654,321.50"})
    text = describe_workbook(p)
    wb = openpyxl.load_workbook(p)
    numbers = {c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row
               if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)}
    assert len(numbers) > 60
    for v in numbers:
        # row numbers run to two digits here; the one year-like cell (B41) is
        # shown as #y, and its digits do appear — in the headings' own dates
        if abs(v) >= 100 and v != 2025:
            for form in {str(v), f"{v:,}", str(int(v))}:
                assert form not in text, v
    for leaked in ("1,00,000", "2500000", "7,654,321", "U12345KA2015PTC012345"):
        assert leaked not in text
    assert '## S1 "Sheet1" — rows 1-14, columns A-D' in text
    assert '5 A"Share capital" B..D#' in text and '8 A"Trade payables" C# D#' in text
    assert '9 A"I) Computer" B..E# F..J#' not in text and 'A"I) Computer" B# C# D#0 E..J#' in text
    assert '40 B"# equity shares of Rs. 10 each fully paid #"' in text
    assert "41 B#y" in text and "42 B#0" in text and "43 B#" in text
    assert 'C"31 March 2025"' in text and 'D"31.03.2025"' in text     # headings keep their dates
    assert 'A"CIN: <id>"' in text


def test_description_of_a_huge_sheet_is_bounded(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ledger"
    ws.append(["Voucher", "Party", "Debit", "Credit"])
    for i in range(5000):
        ws.append([f"V{i}", f"Party number {i} of the ledger", 123456 + i, 654321 + i])
    _grid(wb.create_sheet("Small"), PL_ROWS)
    p = tmp_path / "big.xlsx"
    wb.save(p)
    text = describe_workbook(str(p))
    assert len(text) < layout_ai._SHEET_HEAD + 1500
    assert "more rows not shown" in text and "rows 1-5001" in text
    assert 'A"Revenue from operations" B# C#' in text          # the small sheet is whole
    lay = read_layout(str(p), decide_fn=lambda prompt: {"statements": [], "notes": [], "sheets": []})
    assert lay.status == "ok" and lay.partial_sheets == ["Ledger"]


def test_text_masking_keeps_calendar_labels_only():
    assert mask_text("As at 31.03.2025") == "As at 31.03.2025"
    assert mask_text("(2023 : 10,000,000) Equity shares") == "(2023 : #) Equity shares"
    assert mask_text("Rs 2024.50 received, 19525 more") == "Rs # received, # more"
    assert mask_text("Trade payables (Note 12)") == "Trade payables (Note 12)"
    assert mask_text("PAN ABCDE1234F mail a.b@c.in") == "PAN <id> mail <id>"


# ---------------------------------------------------------------- validation
def test_valid_layout_is_kept_whole(tmp_path):
    lay = laid(build(tmp_path), ANSWER)
    assert lay.status == "ok" and lay.error is None and not lay.dropped and not lay.corrections
    assert [s.kind for s in lay.statements] == ["BS", "PL"]
    bs = lay.statement("BS")
    assert (bs.sheet, bs.first_row, bs.last_row, bs.unit, bs.unit_cell) == ("Sheet1", 4, 14, "rupees", "D2")
    assert bs.col("caption") == 1 and bs.cols("cy") == [3]
    assert bs.years == {"cy": 2025, "py": 2024, "title": 2025}
    assert [n.kind for n in lay.notes] == ["share_capital", "reserves_and_surplus", "inventories",
                                           "long_term_borrowings", "shareholders", "fixed_assets"]
    assert lay.notes_of("reserves_and_surplus")[0].statement_row == 6
    assert lay.sheets["Notes"] == {"role": "notes", "copy_of": None}
    assert lay.model == layout_ai.LAYOUT_MODEL and len(lay.prompt_hash) == 64
    assert lay.usage["calls"] == 1


@pytest.mark.parametrize("patch, reason, survives", [
    ({"sheet": 9}, "not in the workbook", False),
    ({"sheet": "Sheet1"}, "not in the workbook", False),
    ({"sheet": True}, "not in the workbook", False),
    ({"last_row": 400}, "outside the sheet", False),
    ({"first_row": 12, "last_row": 5}, "outside the sheet", False),
    ({"unit_cell": "ZZ9999"}, "unit cell 'ZZ9999' is outside the sheet", True),
    ({"unit": "dozens"}, "unknown unit", True),
    ({"header_row": 9}, "header row 9 is not above", True),
    ({"columns": cols("A:caption B:note_ref C:cy D:py C:py")}, "column C is named twice", False),
    ({"columns": cols("A:caption C:cy D:py B:total_column")}, "unknown role 'total_column'", True),
    ({"columns": cols("A:caption C:cy D:py XY:py")}, "column 'XY' is outside the sheet", True),
    ({"columns": cols("A:caption C:cy D:py") + [{"col": "B", "role": "py", "block": 7}]},
     "unknown block 7", True),
    ({"columns": cols("C:cy D:py")}, "no caption column", False),
    ({"columns": "C"}, "no caption column", False),
    ({"rows": rows(total_assets=99)}, "row 99 (total_assets) is outside rows 4-14", True),
    ({"rows": rows(grand_total=9)}, "row 9: unknown role 'grand_total'", True),
])
def test_invalid_answers_are_dropped_with_a_reason(tmp_path, patch, reason, survives):
    p = build(tmp_path)
    lay = laid(p, answer(BS=patch))
    assert lay.status == "ok"
    assert any(reason in d["reason"] for d in lay.dropped), lay.dropped
    assert (lay.statement("BS") is not None) is survives
    assert lay.statement("PL") is not None                      # the rest is untouched
    st, notes = read_statements(p, lay), read_notes(p, lay)      # and reading never crashes
    found = verify(p, lay, st, notes)
    assert "LAYOUT_ANSWER_DROPPED" in codes(found)
    assert ("STATEMENT_NOT_FOUND" in codes(found)) is not survives or "CFS" in str(found)


def test_unknown_kinds_roles_and_references_are_dropped(tmp_path):
    a = answer(share_capital={"statement_row": 77}, fixed_assets={
        "columns": cols("A:caption B:cy E:gross_closing H:accumulated_closing")})
    a["statements"].append({"kind": "trial_balance", "sheet": 1, "first_row": 1, "last_row": 2,
                            "columns": cols("A:caption B:cy")})
    a["notes"].append({"kind": "related_parties", "sheet": 3, "first_row": 1, "last_row": 2,
                       "columns": cols("A:caption B:cy")})
    a["sheets"] += [{"sheet": 44, "role": "notes"}, {"sheet": 2, "role": "ledger"}, 3]
    a["notes"].append(7)
    lay = laid(build(tmp_path), a)
    reasons = " | ".join(d["reason"] for d in lay.dropped)
    for part in ("unknown kind 'trial_balance'", "unknown kind 'related_parties'", "unknown kind 7",
                 "names sheet 44", "unknown role 'ledger'", "statement row 77 is not inside",
                 "column B: unknown role 'cy'"):
        assert part in reasons, part
    assert lay.notes_of("share_capital")[0].statement_row is None
    assert lay.notes_of("fixed_assets")[0].cols("gross_closing") == [5]


def test_column_years_come_from_the_headings_not_the_model(tmp_path):
    p = build(tmp_path)
    lay = laid(p, answer(BS={"columns": cols("A:caption B:note_ref D:cy C:py")}))
    bs = lay.statement("BS")
    assert bs.cols("cy") == [3] and bs.cols("py") == [4]
    assert (bs.years["cy"], bs.years["py"]) == (2025, 2024)
    assert "swapped" in lay.corrections[0]["reason"]
    assert read_statements(p, lay).find("BS", "share capital").cy_source.cell == "C5"


def test_one_statement_each_the_latest_year_wins_over_a_copy(tmp_path):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, y in (("Balance Sheet In Lakh", 2023), ("Balance Sheet", 2025)):
        _grid(wb.create_sheet(title), {1: ("Particulars", f"31.03.{y}", f"31.03.{y - 1}"),
                                       2: ("Share capital", y * 100, y * 100 - 7)})
    p = tmp_path / "copies.xlsx"
    wb.save(p)
    reg = {"kind": "balance_sheet", "first_row": 2, "last_row": 2, "header_row": 1,
           "columns": cols("A:caption B:cy C:py")}
    lay = laid(p, {"statements": [dict(reg, sheet=1), dict(reg, sheet=2)], "notes": [],
                   "sheets": [{"sheet": 1, "role": "older_year_copy", "copy_of": 2}]})
    assert lay.statement("BS").sheet == "Balance Sheet" and len(lay.statements) == 1
    assert "second copy" in lay.dropped[0]["reason"]
    assert lay.sheets["Balance Sheet In Lakh"] == {"role": "older_year_copy", "copy_of": "Balance Sheet"}
    lay = laid(p, {"statements": [dict(reg, sheet=1), dict(reg, sheet=2)], "notes": [], "sheets": []})
    assert lay.statement("BS").sheet == "Balance Sheet"         # by its heading's year alone


# ---------------------------------------------------------------- the model call
@pytest.mark.parametrize("bad", [None, "not json", [], 7, {"statements": "BS"}])
def test_malformed_answer_is_failed_not_raised(tmp_path, bad):
    lay = laid(build(tmp_path), bad)
    assert lay.status == "failed" and lay.error
    assert lay.statements == [] and lay.notes == [] and lay.sheets == {}


def test_decide_fn_raising_is_failed_and_logged_once(tmp_path, caplog):
    p = build(tmp_path)

    def boom(prompt):
        raise RuntimeError("upstream down")
    with caplog.at_level(logging.WARNING, logger=layout_ai.__name__):
        lay = read_layout(p, decide_fn=boom)
    assert lay.status == "failed" and "RuntimeError" in lay.error and len(caplog.records) == 1
    st, notes = read_statements(p, lay), read_notes(p, lay)
    assert st.line_items == [] and notes["ppe"] == []
    assert "LAYOUT_FAILED" in codes(verify(p, lay, st, notes), "error")
    assert read_layout(str(tmp_path / "missing.xlsx"), decide_fn=boom).status == "failed"


def test_prompt_is_deterministic_and_hash_tracks_model(tmp_path, monkeypatch):
    p, seen = build(tmp_path), []
    a = read_layout(p, decide_fn=lambda prompt: seen.append(prompt) or ANSWER)
    b = read_layout(p, decide_fn=lambda prompt: json.dumps(ANSWER))      # JSON text accepted
    c = read_layout(p, decide_fn=lambda prompt: ANSWER, model="another-model")
    assert seen == [describe_workbook(p)]
    assert a.prompt_hash == b.prompt_hash != c.prompt_hash and c.model == "another-model"
    assert [s.kind for s in b.statements] == ["BS", "PL"]
    monkeypatch.setenv("XBRL_MATCHER_MODEL", "env-model")
    assert read_layout(p, decide_fn=lambda prompt: ANSWER).model == "env-model"


class FakeClient:
    def __init__(self, content=None, stop_reason="tool_use", error=None):
        self.calls, self._error = [], error
        self._msg = SimpleNamespace(content=content or [], stop_reason=stop_reason,
                                    usage=SimpleNamespace(input_tokens=1200, output_tokens=340))
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        if self._error:
            raise self._error
        return self._msg


def tool_use(a):
    return SimpleNamespace(type="tool_use", name="record_layout", input=a)


def test_api_call_shape_usage_and_merged_tool_calls(tmp_path):
    first = {k: (v if k != "notes" else []) for k, v in ANSWER.items()}
    client = FakeClient([SimpleNamespace(type="text", text="here is the layout"),
                         tool_use(first), tool_use({"notes": ANSWER["notes"]})])
    lay = read_layout(build(tmp_path), client=client)
    assert lay.status == "ok" and len(lay.statements) == 2 and len(lay.notes) == 6
    assert lay.usage["input_tokens"] == 1200 and lay.usage["output_tokens"] == 340
    (call,) = client.calls
    assert call["tool_choice"] == {"type": "auto"} and "temperature" not in call
    assert call["model"] == layout_ai.LAYOUT_MODEL and call["tools"][0]["name"] == "record_layout"
    schema = call["tools"][0]["input_schema"]["properties"]
    assert set(schema) == {"statements", "notes", "sheets", "look_closer"}
    region = schema["statements"]["items"]["properties"]
    assert not {"value", "amount", "figure"} & set(region)      # nowhere to return a number
    assert region["columns"]["type"] == region["rows"]["type"] == "string"
    assert "gross_closing" in region["columns"]["description"]
    assert "#" in call["system"] and call["messages"][0]["content"] == describe_workbook(build(tmp_path))


@pytest.mark.parametrize("client", [
    FakeClient([SimpleNamespace(type="text", text="the balance sheet is on sheet 1")]),
    FakeClient([tool_use(ANSWER)], stop_reason="max_tokens"),
    FakeClient(error=TimeoutError("timed out")),
])
def test_api_failures_fail_closed(tmp_path, client):
    lay = read_layout(build(tmp_path), client=client)
    assert lay.status == "failed" and lay.error and lay.statements == []


def test_a_workbook_too_big_for_one_prompt_is_asked_in_parts(tmp_path, monkeypatch):
    p, seen = build(tmp_path), []
    monkeypatch.setattr(layout_ai, "_CALL_CAP", 900)

    def decide(prompt):
        seen.append(prompt)
        part = {"statements": [], "notes": [], "sheets": []}
        if '## S1 "Sheet1"' in prompt:
            part["statements"] = ANSWER["statements"][:1]
        if '## S2 "Sheet2"' in prompt:
            part["statements"] = part["statements"] + ANSWER["statements"][1:]
        return part
    lay = read_layout(p, decide_fn=decide)
    assert len(seen) > 1 and lay.usage["calls"] == len(seen) and "(Part 1 of" in seen[0]
    assert [s.kind for s in lay.statements] == ["BS", "PL"]
    monkeypatch.setattr(layout_ai, "_MAX_CALLS", 2)              # more parts than allowed
    lay = read_layout(p, decide_fn=decide)
    assert lay.status == "failed" and "prompts" in lay.error


def test_a_large_sheet_is_shown_in_full_when_the_model_asks(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Everything"
    _grid(ws, PL_ROWS)
    for i in range(900):
        ws.cell(20 + i, 1, f"Note line {i} with a long caption to fill the sheet")
        ws.cell(20 + i, 2, 5000 + i)
    ws.cell(950, 1, "Closing line far down")
    p, seen = tmp_path / "one_sheet.xlsx", []
    wb.save(p)
    pl = dict(ANSWER["statements"][1], sheet=1)

    def decide(prompt):
        seen.append(prompt)
        if len(seen) == 1:
            return {"statements": [], "notes": [], "sheets": [], "look_closer": [1, 5]}
        return {"statements": [pl], "notes": [], "sheets": [{"sheet": 1, "role": "statement_and_notes"}]}
    lay = read_layout(str(p), decide_fn=decide)
    assert len(seen) == 2 and "more rows not shown" in seen[0]
    assert "Closing line far down" in seen[1] and "more rows not shown" not in seen[1]
    assert lay.statement("PL").sheet == "Everything" and lay.partial_sheets == []


# ---------------------------------------------------------------- reading
def test_statements_and_notes_equal_the_rule_readers(tmp_path):
    """Unnamed sheets, indented note captions, Roman-numbered asset classes:
    the layout reader returns the pipeline's own types with the rule
    readers' figures and source cells."""
    p = build(tmp_path)
    lay, st, notes, found = read_all(p, ANSWER)
    rule = extract_statements(p)
    assert rule.meta["sections"] == st.meta["sections"] == {"BS": "Sheet1", "PL": "Sheet2"}
    assert lines(st) == lines(rule) and len(lines(st)) == 18
    assert st.meta["headers"]["BS"] == (3, 1) and st.meta["reader"] == "layout"
    assert st.meta["units"]["BS"] == {"unit": "rupees", "factor": 1, "display_divisor": 1,
                                      "cell": "Sheet1!D2", "suggested_scale": 1}
    sc = st.find("BS", "share capital")
    assert (sc.cy_value, sc.cy_source.document, sc.cy_source.cell, sc.note_ref) == \
        (500000, "book.xlsx", "C5", "3")

    old = rule_notes(p, rule.meta["sections"].values())
    new = flatten_notes(notes)
    assert set(new) == {"share_capital_classes", "reserves_components", "inventory_classes",
                        "ppe", "shareholders", "note: long term borrowings"}
    assert {k: v for k, v in new.items() if not k.startswith("note: ")} == flatten_notes(old)
    share = notes["share_capital_classes"]
    assert isinstance(share, ShareCapitalNote) and share.source.cell == "D7"
    assert (share.par_value, share.issued_shares, share.authorised_value) == (10, 50000, 600000)
    general, surplus = notes["reserves_components"]
    assert isinstance(surplus, ReservesNote) and general.component_label == "General Reserve"
    assert general.cy == {"opening": 40000, "other": 10000, "closing": 50000}
    assert surplus.cy == {"opening": 205100, "profit": 100500, "transfer_gr": 10000, "closing": 295600}
    assert surplus.source.cell == "D19" and surplus.rollforward_gap() == 0
    assert surplus.as_schedule_entry("m") == old["reserves_components"][1].as_schedule_entry("m")
    inv = notes["inventory_classes"]
    assert isinstance(inv, InventoriesNote)
    assert (inv.component_label, inv.value, inv.total, inv.source.cell) == \
        ("Raw materials", 136700, 236700, "D23")
    computer, vehicle = notes["ppe"]
    assert isinstance(vehicle, PPEAssetClass) and computer.label == "Computer"
    assert (vehicle.gross_opening, vehicle.additions, vehicle.disposals, vehicle.gross_closing,
            vehicle.accumulated_opening, vehicle.depreciation, vehicle.accumulated_closing) == \
        (500000, 100000, 0, 600000, 142000, 58000, 200000)
    assert vehicle.source == old["ppe"][1].source
    assert [(h.name, h.shares, h.percentage, h.source.cell) for h in notes["shareholders"]] == \
        [("A Kumar", 30000, Decimal("0.6"), "E35"), ("B Rao", 17500, Decimal("0.35"), "E36")]
    assert isinstance(notes["shareholders"][0], Shareholder)
    loans = notes["note_lines"]["Long-term borrowings"]
    assert isinstance(loans[0], NoteLine)
    assert [(l.label, l.value, l.py_value, l.source.cell) for l in loans] == \
        [("Term loan from bank", 150300, 120200, "D28"), ("Loans from directors", 60000, 60000, "D29")]

    # the proof: nothing to ask the CS, every note ties to its line in rupees
    assert codes(found, "error", "warning") == ["STATEMENT_NOT_FOUND"]      # no cash flow here
    ties = {f["detail"]["key"]: f["detail"]["factor"] for f in found if f["code"] == "NOTE_TIES"}
    assert ties == {"share_capital_classes": "1", "reserves_components": "1", "ppe": "1",
                    "inventory_classes": "1", "Long-term borrowings": "1"}
    cmp = compare_with_rules(p, st, notes)
    loans_cmp = cmp["notes"].pop("note: long term borrowings")
    assert all(not d["different"] and not d["only_rules"] and not d["only_layout"]
               for g in ("statements", "notes") for d in cmp[g].values()) and not cmp["captions"]
    # the one place the readers part: on an unnamed statement sheet the rule
    # reader takes the balance sheet's own 'Long-term borrowings' line for the
    # note's title and reads the line under it — reported, never hidden
    assert [k for k, _ in loans_cmp["only_rules"]] == ["trade payables#1|cy", "trade payables#1|py"]
    assert len(loans_cmp["only_layout"]) == 4


def _three_on_one_sheet(tmp_path, pad=25):
    """BS, P&L and cash flow under one another on one sheet, each header far
    below a block of address lines."""
    blocks = {
        "balance_sheet": [("EQUITY AND LIABILITIES", None, None), ("Share capital", 61000, 59000),
                          ("Trade payables", 27000, 21000), ("TOTAL", 88000, 80000),
                          ("ASSETS", None, None), ("Inventories", 43000, 37000),
                          ("Cash and cash equivalents", 45000, 43000), ("TOTAL", 88000, 80000)],
        "profit_and_loss": [("Revenue from operations", 512000, 431000),
                            ("Employee benefits expense", 255000, 209000),
                            ("Other expenses", 200000, 180000), ("Total expenses", 455000, 389000),
                            ("Profit before tax", 57000, 42000), ("Profit for the period", 43000, 31000)],
        "cash_flow": [("Cash flows from operating activities", None, None),
                      ("Net cash from operating", 31000, 12000),
                      ("Cash flows from investing activities", None, None),
                      ("Purchase of assets", -29000, -8000), ("Net increase in cash", 2000, 4000)]}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Financial Statements"
    r, regions = 1, []
    for kind, body in blocks.items():
        for k in range(pad):
            ws.cell(r, 1, f"Company line {k}")
            r += 1
        _grid(ws, {r: ("Particulars", "31 March 2025", "31 March 2024")})
        regions.append({"kind": kind, "sheet": 1, "header_row": r, "first_row": r + 1,
                        "last_row": r + len(body), "columns": cols("A:caption B:cy C:py")})
        for label, cy, py in body:
            r += 1
            _grid(ws, {r: (label, cy, py)})
        r += 3
    regions[0]["rows"] = rows(total_liabilities=regions[0]["first_row"] + 3,
                              total_assets=regions[0]["last_row"])
    p = tmp_path / "one.xlsx"
    wb.save(p)
    return str(p), {"statements": regions, "notes": [], "sheets": [{"sheet": 1, "role": "statement"}]}


def test_three_statements_on_one_sheet_with_headers_far_down(tmp_path):
    p, a = _three_on_one_sheet(tmp_path)
    lay, st, notes, found = read_all(p, a)
    assert st.meta["sections"] == {s: "Financial Statements" for s in ("BS", "PL", "CFS")}
    valued = lambda res: [l for l in lines(res) if l[2] is not None]
    assert valued(st) == valued(extract_statements(p)) and len(valued(st)) == 15
    # each statement ends at its own last line: the next block's address
    # lines (which the rule reader takes as headings) are not read
    assert len(lines(st)) == 19 and not any("Company line" in l[1] for l in lines(st))
    assert st.find("CFS", "purchase of assets").cy_value == -29000
    assert codes(found, "error", "warning") == []


def test_side_by_side_balance_sheet_reads_both_blocks(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Balance Sheet"
    _grid(ws, {1: ("Particulars", "31.03.2025", "31.03.2024", "", "Particulars", "31.03.2025", "31.03.2024"),
               2: ("Share capital", 100000, 100000, "", "Fixed assets", 150000, 120000),
               3: ("Reserves", 50000, 20000, "", "Inventories", 30000, 40000),
               4: ("Trade payables", 30000, 40000),
               5: ("Total", 180000, 160000, "", "Total", 180000, 160000)})
    p = str(tmp_path / "t.xlsx")
    wb.save(p)
    a = {"sheets": [], "notes": [], "statements": [{
        "kind": "balance_sheet", "sheet": 1, "header_row": 1, "first_row": 2, "last_row": 5,
        "columns": cols("A:caption B:cy C:py", 1) + cols("E:caption F:cy G:py", 2),
        "rows": [{"row": 5, "role": "total_liabilities", "block": 1},
                 {"row": 5, "role": "total_assets", "block": 2}]}]}
    lay, st, notes, found = read_all(p, a)
    assert lines(st) == lines(extract_statements(p)) and len(lines(st)) == 7
    fa = st.find("BS", "fixed assets")
    assert (fa.cy_source.cell, fa.py_source.cell) == ("F2", "G2")
    assert codes(found, "error") == [] and "BS_TOTALS_NOT_LOCATED" not in codes(found)
    wb["Balance Sheet"]["B5"], wb["Balance Sheet"]["F5"] = 180000.25, 180000.75   # paise apart:
    wb.save(p)                                                   # said, not an error
    side = [f for f in read_all(p, a)[3] if f["code"] == "BS_SIDES_DIFFER"]
    assert [f["severity"] for f in side] == ["info"]
    wb["Balance Sheet"]["B5"], wb["Balance Sheet"]["F5"] = 180000, 181000   # the sides no longer agree
    wb.save(p)
    lay, st, notes, found = read_all(p, a)
    side = next(f for f in found if f["code"] == "BS_SIDES_DIFFER")
    assert side["severity"] == "error" and side["cells"] == ["Balance Sheet!B5", "Balance Sheet!F5"] and "1000" in side["message"]
    assert "TOTAL_NOT_PROVEN" in codes(found)                    # and that total does not add


def _inner_column_sheet(tmp_path):
    """Headed 'In Thousands' while the cells store rupees shown '#,##0,';
    outline letters in the Particulars column; line items in an unheaded
    column left of the dated one (sub-totals); a CY − PY working column."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Balance Sheet "
    ws["A1"] = "Balance Sheet as at 31st March, 2025          In Thousands"
    ws["A2"] = "Particulars"; ws["F2"] = "As at"; ws["G2"] = "As at"
    ws["D3"] = "Note No."; ws["F3"] = "31.03.2025"; ws["G3"] = "31.03.2024"
    body = [("A", "Shareholders' Funds", None, None, None, None),
            (None, "Share Capital", "B", 61000000, None, 61000000),
            (None, "Reserves And Surplus", "C", -4700500.25, None, -9300200.75),
            (None, None, None, None, 56299499.75, 51699799.25),
            ("B", "Current Liabilities", "E", None, None, None),
            (None, "Trade Payables", None, 23790738.5, None, 20875900.25),
            (None, "Other Current Liabilities", None, 24789361.25, None, 23561502.5),
            (None, None, None, None, 48580099.75, 44437402.75)]
    for i, (mark, label, note, inner, total, py) in enumerate(body, 4):
        ws.cell(i, 1, mark); ws.cell(i, 3, label); ws.cell(i, 4, note)
        for col, v in ((5, inner), (6, total), (7, py)):
            if v is not None:
                ws.cell(i, col, v).number_format = "#,##0,"
        cy = inner if inner is not None else total
        if cy is not None and py is not None:
            ws.cell(i, 8, cy - py)
    p = str(tmp_path / "inner.xlsx")
    wb.save(p)
    a = {"sheets": [], "notes": [], "statements": [{
        "kind": "balance_sheet", "sheet": 1, "header_row": 2, "first_row": 4, "last_row": 11,
        "unit": "thousands", "unit_cell": "A1",
        "columns": cols("C:caption D:note_ref E:cy F:cy G:py H:working")}]}
    return p, a


def test_inner_column_outline_marks_and_display_scale(tmp_path):
    p, a = _inner_column_sheet(tmp_path)
    lay, st, notes, found = read_all(p, a)
    rule = extract_statements(p)
    assert lines(st) == lines(rule) and len(lines(st)) == 8
    sc = st.find("BS", "share capital")
    assert (sc.cy_source.cell, sc.py_source.cell, sc.note_ref) == ("E5", "G5", "B")
    assert {li.label for li in st.line_items} >= {"Shareholders' Funds", "Current Liabilities"}
    assert not {"A", "B"} & {li.label for li in st.line_items}
    # declared in thousands, but the cells hold rupees: never x1000 them
    assert st.meta["units"]["BS"] == {"unit": "thousands", "factor": 1000, "display_divisor": 1000,
                                      "cell": "Balance Sheet !A1", "suggested_scale": 1}
    assert codes(found, "error", "warning") == ["STATEMENT_NOT_FOUND"] * 2     # sub-totals add
    assert read_statements(p, lay, {"BS": 1000}).find("BS", "share capital").cy_value == 61000000000


def test_notes_in_lakhs_tie_to_the_statement_at_their_unit(tmp_path):
    """Statements in lakhs, the fixed-assets schedule on its own sheet in
    rupees, inventories in thousands: each ties at its own unit."""
    k = Decimal(100000)
    p = build(tmp_path, Sheet1={"D2": "Rs. in lakhs", **{
        f"{c}{r}": float(Decimal(BS_ROWS[r][i]) / k) for r in BS_ROWS for i, c in ((2, "C"), (3, "D"))
        if len(BS_ROWS[r]) > 2 and isinstance(BS_ROWS[r][i], int)}},
        Notes={f"{c}{r}": NOTE_ROWS[r][i] / 1000 for r in (23, 24, 25) for i, c in ((3, "D"), (4, "E"))})
    a = answer(BS={"unit": "lakhs"})
    a["notes"] = [n for n in a["notes"] if n["kind"] in ("inventories", "fixed_assets")]
    lay, st, notes, found = read_all(p, a)
    assert st.find("BS", "tangible assets").cy_value == Decimal("6.13")
    assert st.meta["units"]["BS"]["suggested_scale"] == 100000
    ties = {f["detail"]["key"]: f["detail"]["factor"] for f in found if f["code"] == "NOTE_TIES"}
    assert ties == {"ppe": "0.00001", "inventory_classes": "0.01"}
    assert "multiplied by 1/100000" in next(f["message"] for f in found if f["detail"].get("key") == "ppe")
    assert notes["ppe"][0].gross_closing == 355000              # read as written, never scaled here


# ---------------------------------------------------------------- the proof
def test_proof_flags_figures_nobody_read(tmp_path):
    # the statement's last line left outside the rows; a column never named;
    # two current-year columns filled on one row
    p = build(tmp_path, Sheet1={"F6": 777000, "F7": 888000, "F8": 999000}, Sheet2={"D5": 400200})
    a = answer(BS={"last_row": 13, "rows": []},
               PL={"columns": cols("A:caption B:cy D:cy C:py")})
    lay, st, notes, found = read_all(p, a)
    by = {f["code"]: f for f in found}
    assert by["FIGURE_OUTSIDE_RANGE"]["cells"] == ["Sheet1!C14", "Sheet1!D14"]
    assert "column F holds 3 figure(s)" in by["UNNAMED_COLUMN"]["message"]
    assert by["UNNAMED_COLUMN"]["cells"] == ["Sheet1!F6", "Sheet1!F7", "Sheet1!F8"]
    assert by["UNREAD_FIGURE"]["cells"] == ["Sheet2!D5"] and by["UNREAD_FIGURE"]["severity"] == "error"
    assert by["BS_TOTALS_NOT_LOCATED"]["severity"] == "info"
    assert all(f["message"].endswith((".", "?")) for f in found)


def test_proof_flags_a_total_that_does_not_add(tmp_path):
    # Schedule III's "(b) total outstanding dues of creditors…" is a line, not a total
    p = build(tmp_path, Sheet1={"A8": "(b) total outstanding dues of creditors other than micro enterprises"})
    lay, st, notes, found = read_all(p, ANSWER)
    assert "TOTAL_NOT_PROVEN" not in codes(found)                # leaves, both sides, P&L totals
    p = build(tmp_path, "off.xlsx", Sheet2={"B7": 829000})
    lay, st, notes, found = read_all(p, ANSWER)
    [f] = [f for f in found if f["code"] == "TOTAL_NOT_PROVEN"]
    assert f["cells"] == ["Sheet2!B7"] and "'Total expenses'" in f["message"]
    assert f["detail"] == {"section": "PL", "year": "cy", "total": "829000", "nearest": "820000"}
    assert "off by 9000" in f["message"]


def test_proof_flags_notes_that_do_not_add_or_tie(tmp_path):
    p = build(tmp_path, Notes={"D24": 90000, "D29": 61000, "D19": 300000, "D20": 350000},
              FA={"E11": 960000})
    lay, st, notes, found = read_all(p, ANSWER)
    untied = {f["detail"]["key"]: f for f in found if f["code"] == "NOTE_NOT_TIED"}
    # inventories' printed total still ties; its lines no longer add to it
    assert set(untied) == {"reserves_components"}
    assert untied["reserves_components"]["cells"] == ["Sheet1!C6", "Notes!D20"]
    assert "350000" in untied["reserves_components"]["message"] and "345600" in untied["reserves_components"]["message"]
    sums = {(f["detail"]["region"], f["detail"].get("role")): f for f in found
            if f["code"] == "NOTE_TOTAL_MISMATCH"}
    assert set(sums) == {("inventories", None), ("long_term_borrowings", None),
                         ("fixed_assets", "gross_closing")}
    assert sums[("fixed_assets", "gross_closing")]["cells"] == ["FA!E11"]
    assert sums[("inventories", None)]["detail"] == {      # incl. which note region it is about
        "region": "inventories", "sum": "226700", "total": "236700",
        "note": "inventory_classes", "at": "Notes!23"}
    # a line the layout left without a role inside the reserves rows is a figure nobody read
    a = answer(reserves_and_surplus={"rows": [r for r in ANSWER["notes"][1]["rows"] if r["row"] != 12]})
    lay, st, notes, found = read_all(build(tmp_path, "gap.xlsx"), a)
    unread = [f for f in found if f["code"] == "UNREAD_FIGURE"]
    assert [f["cells"] for f in unread] == [["Notes!D12", "Notes!E12"]]


def test_proof_reports_every_disagreement_with_the_rule_reader(tmp_path):
    # no years in the headings: the rule reader takes the first amount column
    # as the current year; this layout says the other way round
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Profit and Loss"
    _grid(ws, {1: ("Particulars", "Amount", "Amount"), 2: ("Revenue from operations", 512000, 431000),
               3: ("Other income", 7000, 7000), 4: ("Finance costs", 61000, None)})
    p = str(tmp_path / "pl.xlsx")
    wb.save(p)
    a = {"sheets": [], "notes": [], "statements": [{
        "kind": "profit_and_loss", "sheet": 1, "header_row": 1, "first_row": 2, "last_row": 4,
        "columns": cols("A:caption C:cy B:py")}]}
    lay, st, notes, found = read_all(p, a)
    differs = sorted((f["detail"]["figure"], f["detail"]["rule"], f["detail"]["layout"])
                     for f in found if f["code"] == "RULE_READER_DIFFERS")
    assert differs == [("revenue from operations#1|cy", "512000", "431000"),
                       ("revenue from operations#1|py", "431000", "512000")]
    assert [f["detail"]["figure"] for f in found if f["code"] == "RULE_READER_ONLY"] == ["finance costs#1|cy"]
    assert [f["detail"]["figure"] for f in found if f["code"] == "LAYOUT_READER_ONLY"] == ["finance costs#1|py"]
    cmp = compare_with_rules(p, st, notes)["statements"]["PL"]
    assert cmp["equal"] == ["other income#1|cy", "other income#1|py"]
    assert (cmp["rule_sheet"], cmp["layout_sheet"]) == ("Profit and Loss", "Profit and Loss")
    # a note the rule reader finds and the layout did not name, and the other way round
    p = build(tmp_path)
    a = answer()
    a["notes"] = [n for n in a["notes"] if n["kind"] != "inventories"]
    a["notes"][0]["rows"] = rows(authorised=5, issued=5)
    lay, st, notes, found = read_all(p, a)
    only = {(f["code"], f["detail"]["group"], f["detail"]["figure"]) for f in found
            if f["code"] in ("RULE_READER_ONLY", "RULE_READER_DIFFERS")
            and not f["detail"]["group"].startswith("note: ")}
    assert only == {("RULE_READER_ONLY", "inventory_classes", "value"),
                    ("RULE_READER_ONLY", "inventory_classes", "total"),
                    ("RULE_READER_DIFFERS", "share_capital_classes", "issued_value")}
    # the rule reader on another sheet (the CS's pick) is said in one sentence
    wb = openpyxl.load_workbook(p)
    _grid(wb.create_sheet("Old BS"), {1: ("Particulars", "31 March 2023", "31 March 2022"),
                                      2: ("Share capital", 400000, 400000)})
    wb.save(p)
    found = read_all(p, ANSWER, {"BS": {"sheet": "Old BS", "scale": 1000}})[3]
    other = next(f for f in found if f["code"] == "RULE_READER_OTHER_SHEET")
    assert other["detail"] == {"section": "BS", "rule_sheet": "Old BS", "layout_sheet": "Sheet1"}
    assert ("share capital#1|cy", "400000", "500000") in {
        (f["detail"]["figure"], f["detail"]["rule"], f["detail"]["layout"])
        for f in found if f["code"] == "RULE_READER_DIFFERS"}       # compared as written


# ---------------------------------------------------------------- export
def test_standard_workbook_round_trip_is_lossless(tmp_path):
    key = lambda res: [(li.section, li.label, li.cy_value, li.py_value, li.note_ref)
                       for li in res.line_items]
    for build_one, n in ((lambda: (build(tmp_path), ANSWER), 18),
                         (lambda: _three_on_one_sheet(tmp_path), 19),
                         (lambda: _inner_column_sheet(tmp_path), 8)):
        p, a = build_one()
        lay, st, notes, _ = read_all(p, a)
        out = to_standard_workbook(st, notes, str(tmp_path / f"standard_{n}.xlsx"))
        back = extract_statements(out)
        assert key(back) == key(st) and len(key(st)) == n
        assert set(back.meta["sections"].values()) <= {"Balance Sheet", "Profit and Loss", "Cash Flow"}
        assert template_version(out) == TEMPLATE_VERSION
    wb = openpyxl.load_workbook(str(tmp_path / "standard_18.xlsx"))
    ws = wb["Balance Sheet"]
    assert [c.value for c in ws[2]] == ["Particulars", "Note", "Current year", "Previous year",
                                        "Source", "Source (prior)"]
    row = next(r for r in ws.iter_rows(min_row=4, values_only=True) if r[0] == "Share capital")
    assert row == ("Share capital", "3", 500000, 500000, "Sheet1!C5", "Sheet1!D5")
    shown = {(r[0], r[1]): r[2] for r in wb["Notes read"].iter_rows(min_row=2, values_only=True)}
    assert shown[("ppe", "vehicle|gross_closing")] == 600000
    assert shown[("reserves_components", "profit and loss account|cy|closing")] == 295600
    # a caption or source that carries a year must not pass for a dated column on the way back
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "B-S 31.03.2025"
    _grid(ws, {1: ("Particulars", "31.03.2025", "31.03.2024"),      # 17 significant digits: a
               2: ("Balance as at 31 March 2025", 53743739.284325875, 4100.75),   # formula's result
               3: ("", 53743739.284325875, "1234567890123456789.125"), 4: ("Whole", 7, -3)})
    p = str(tmp_path / "dated.xlsx")
    from extraction.layout_read import _exact_floats
    with _exact_floats():                    # as Excel saves it; openpyxl alone rounds to 16 digits
        wb.save(p)
    lay, st, notes, _ = read_all(p, {"sheets": [], "notes": [], "statements": [{
        "kind": "balance_sheet", "sheet": 1, "first_row": 2, "last_row": 4,
        "columns": cols("A:caption B:cy C:py")}]})
    out = to_standard_workbook(st, notes, str(tmp_path / "dated_out.xlsx"))
    big = Decimal("53743739.284325875")
    assert key(extract_statements(out)) == key(st) == [
        ("BS", "Balance as at 31 March 2025", big, Decimal("4100.75"), None),
        ("BS", "", big, Decimal("1234567890123456789.125"), None), ("BS", "Whole", 7, -3, None)]
    cells = openpyxl.load_workbook(out)["Balance Sheet"]
    assert [type(cells.cell(r, 3).value) for r in (4, 5, 6)] == [float, float, int]   # numbers stay numbers
    import openpyxl.cell._writer as writer
    assert writer.safe_string(0.1 + 0.2) == "0.3"                 # the writer is left as it was


def test_a_nil_movement_row_leaves_a_balances_only_reserves_note_alone(tmp_path):
    """A list of reserves with balances only, plus adjustment rows showing
    nil: the year's change stays closing - opening (as the rule reader)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Notes 1-9"
    _grid(ws, {1: ("Reserves and Surplus",),
               2: ("", "", "Figures as at the end of 31/03/2024", "Figures as at the end of 31/03/2023"),
               3: ("Capital Reserves", "", 0, 0), 4: ("Surplus", "", 116251984, 116477672),
               5: ("Additional depreciation", "", 0, 0), 6: ("", "Total", 116251984, 116477672)})
    p = str(tmp_path / "balances.xlsx")
    wb.save(p)
    a = {"sheets": [], "statements": [], "notes": [{
        "kind": "reserves_and_surplus", "title": "Reserves and Surplus", "sheet": 1, "title_cell": "A1",
        "first_row": 3, "last_row": 6, "columns": cols("A:caption B:caption C:cy D:py"),
        "rows": rows(component=[3, 4], deduction=5, total=6)}]}
    lay, st, notes, found = read_all(p, a)
    [surplus] = notes["reserves_components"]
    assert surplus.cy == {"closing": 116251984, "opening": 116477672}
    entry = surplus.as_schedule_entry("m")
    assert entry["changes"] == -225688 and "profit" not in entry
    [old] = rule_notes(p)["reserves_components"]
    assert entry == old.as_schedule_entry("m")
    assert "UNREAD_FIGURE" not in codes(found) and "NOTE_TOTAL_MISMATCH" not in codes(found)


def test_note_lines_with_inner_column_sub_totals_and_less_lines(tmp_path):
    """Line items in an inner column, an unlabelled sub-total row, a 'Total'
    row, a 'Less:' line printed positive, a line that only had a figure last
    year: all read or accounted for, and the note adds up."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Profit And Loss"
    _grid(ws, {1: ("", "", "Particulars", "", "", "31.03.2025", "31.03.2024"),
               2: ("", "", "Changes in stock", "", 70500, "", 61200),
               5: ("", "Changes in stock"),
               6: ("", "", "Opening Stock", "", 310700, "", 371900),
               7: ("", "", "Less: Closing Stock", "", 240200, "", 310700),
               8: ("", "", "Stock written off", "", "", "", 0),
               9: ("", "", "Samples", "", "", "", 4400),
               10: ("", "", "", "", "", 70500, 65600),
               11: ("", "", "", "", "Total", 70500, 65600)})
    p = str(tmp_path / "inner_note.xlsx")
    wb.save(p)
    a = {"sheets": [], "statements": [{
        "kind": "profit_and_loss", "sheet": 1, "header_row": 1, "first_row": 2, "last_row": 2,
        "columns": cols("C:caption E:cy F:cy G:py")}],
        "notes": [{"kind": "other_note", "title": "Changes in stock", "sheet": 1, "title_cell": "B5",
                   "statement": "profit_and_loss", "statement_row": 2, "first_row": 6, "last_row": 11,
                   "columns": cols("C:caption E:cy F:cy G:py")}]}
    lay, st, notes, found = read_all(p, a)
    got = [(l.label, l.value, l.py_value, l.source.cell) for l in notes["note_lines"]["Changes in stock"]]
    assert got == [("Opening Stock", 310700, 371900, "E6"), ("Less: Closing Stock", 240200, 310700, "E7"),
                   ("Stock written off", 0, 0, "E8"), ("Samples", 0, 4400, "E9")]
    assert not {"UNREAD_FIGURE", "NOTE_TOTAL_MISMATCH", "NOTE_NOT_TIED"} & set(codes(found))
    tie = next(f for f in found if f["code"] == "NOTE_TIES")
    assert tie["cells"] == ["Profit And Loss!E2", "Profit And Loss!F11"] and tie["detail"]["factor"] == "1"


def test_a_note_that_is_a_difference_and_a_note_whose_sub_total_is_the_statement_figure(tmp_path):
    """Closing and opening stock with their difference as the note's last
    line; and a note whose range runs on to a combined total: the proof takes
    the printed figure the lines make, and the one the statement shows."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PL"
    _grid(ws, {1: ("Particulars", "31 March 2025", "31 March 2024"),
               2: ("Purchases", 905100, 810000), 3: ("Changes in inventories", -70500, 61200),
               6: ("Changes in inventories",),
               7: ("Inventories at the end of the year",), 8: ("Traded goods", 310700, 240200),
               9: ("", 310700, 240200),
               10: ("Inventories at the beginning of the year",), 11: ("Traded goods", 240200, 301400),
               12: ("", 240200, 301400),
               13: ("Net (increase)/decrease in inventory", -70500, 61200),
               16: ("Purchases",), 17: ("Purchases of goods", 925100, 830000), 18: ("Less: GST", 20000, 20000),
               19: ("", 905100, 810000), 20: ("Total purchases and stock change", 834600, 871200)})
    p = str(tmp_path / "difference.xlsx")
    wb.save(p)
    note = {"kind": "other_note", "sheet": 1, "statement": "profit_and_loss",
            "columns": cols("A:caption B:cy C:py")}
    a = {"sheets": [], "statements": [{
        "kind": "profit_and_loss", "sheet": 1, "header_row": 1, "first_row": 2, "last_row": 3,
        "columns": cols("A:caption B:cy C:py")}], "notes": [
        dict(note, title="Changes in inventories", first_row=7, last_row=13, statement_row=3,
             rows=rows(total=13)),
        dict(note, title="Purchases", first_row=17, last_row=20, statement_row=2, rows=rows(total=20))]}
    lay, st, notes, found = read_all(p, a)
    assert not {"UNREAD_FIGURE", "NOTE_TOTAL_MISMATCH", "NOTE_NOT_TIED"} & set(codes(found))
    ties = {f["detail"]["key"]: f["cells"] for f in found if f["code"] == "NOTE_TIES"}
    assert ties == {"Changes in inventories": ["PL!B3", "PL!B13"], "Purchases": ["PL!B2", "PL!B19"]}
    wb["PL"]["B11"] = 250200                                     # now nothing the note prints adds up
    wb.save(p)
    found = read_all(p, a)[3]
    assert [f["detail"]["region"] for f in found if f["code"] == "NOTE_TOTAL_MISMATCH"] == ["other_note"]


def test_a_statement_headed_with_another_year_is_asked_about(tmp_path):
    """A cash flow left over from last year: one 'Amount' heading over line
    items and sub-totals (both this statement's only year), dated in its
    title alone."""
    p = build(tmp_path)
    wb = openpyxl.load_workbook(p)
    _grid(wb.create_sheet("Cash flow statement"), {
        1: ("Cash Flow Statement for the year ended 31st March 2024",),
        3: ("Particulars", "Amount (Rs.)", "Amount (Rs.)"),
        4: ("Cash flows from operating activities",), 5: ("Net profit", "", 80200),
        6: ("Depreciation", 38000), 7: ("Interest", 4000), 8: ("", "", 42000),
        9: ("Net cash from operating activities", "", 122200)})
    wb.save(p)
    a = answer()
    a["statements"].append({"kind": "cash_flow", "sheet": 5, "header_row": 3, "first_row": 4,
                            "last_row": 9, "columns": cols("A:caption B:cy C:cy")})
    lay, st, notes, found = read_all(p, a)
    assert lay.statement("CFS").years == {"title": 2024}
    [f] = [f for f in found if f["code"] == "STATEMENT_YEAR_DIFFERS"]
    assert f["detail"] == {"section": "CFS", "year": 2024, "latest": 2025} and "headed 2024" in f["message"]
    assert [(li.label, li.cy_value, li.py_value) for li in st.by_section("CFS") if li.has_value()] == [
        ("Net profit", 80200, None), ("Depreciation", 38000, None), ("Interest", 4000, None),
        ("", 42000, None), ("Net cash from operating activities", 122200, None)]
    assert "TOTAL_NOT_PROVEN" not in codes(found)                # the sub-total is its inner column
    # the rule reader takes the second 'Amount' column for the previous year: reported
    assert {f["detail"]["figure"] for f in found if f["code"] == "RULE_READER_ONLY"
            and f["detail"]["group"] == "CFS"} == {"net profit#1|py", "(no caption)#1|py",
                                                    "net cash from operating activities#1|py"}


def test_columns_and_rows_as_short_strings(tmp_path):
    """The tool's own form: 'C:cy D:py' and '9:total_liabilities' — every
    entry still checked, a bad one dropped with its reason."""
    p = build(tmp_path)
    a = answer(BS={"columns": "A:caption B:note_ref C:cy D:py", "rows": "9:total_liabilities 14:total_assets"},
               fixed_assets={"columns": "A:caption B:gross_opening C:additions D:disposals E:gross_closing "
                                        "F:accumulated_opening G:charge_for_year H:accumulated_closing I..J:net"},
               reserves_and_surplus={"columns": "B:caption, D:cy, E:py", "rows": " ".join(
                   f"{r['row']}:{r['role']}" for r in ANSWER["notes"][1]["rows"])})
    lay, st, notes, found = read_all(p, a)
    assert not lay.dropped and lines(st) == lines(read_all(p, ANSWER)[1])
    assert flatten_notes(notes) == flatten_notes(read_all(p, ANSWER)[2])
    assert lay.statement("BS").rows == [(9, "total_liabilities", 1), (14, "total_assets", 1)]
    lay = laid(p, answer(BS={"columns": "A:caption C:cy D:py B:sum Q:py D C:py:x",
                             "rows": "9:total_liabilities x:total_assets 14 14:total_assets:3"}))
    reasons = " | ".join(d["reason"] for d in lay.dropped)
    for part in ("column B: unknown role 'sum'", "column 'Q' is outside the sheet",
                 "column D: unknown role None", "column C: unknown block 'x'",
                 "row 'x' (total_assets) is outside", "row 14: unknown role None"):
        assert part in reasons, (part, reasons)
    bs = lay.statement("BS")
    assert [(c.col, c.role) for c in bs.columns] == [(1, "caption"), (3, "cy"), (4, "py")]
    assert bs.rows == [(9, "total_liabilities", 1), (14, "total_assets", 1)]   # no blocks on this sheet
    # a side-by-side sheet writes its right block as COLUMN:role:2
    wb = openpyxl.Workbook()
    _grid(wb.active, {1: ("Particulars", "31.03.2025", "31.03.2024", "", "Particulars", "31.03.2025", "31.03.2024"),
                      2: ("Share capital", 100000, 100000, "", "Fixed assets", 100000, 100000)})
    p = str(tmp_path / "t2.xlsx")
    wb.save(p)
    lay = laid(p, {"sheets": [], "notes": [], "statements": [{
        "kind": "balance_sheet", "sheet": 1, "first_row": 2, "last_row": 2,
        "columns": "A:caption B:cy C:py E:caption:2 F:cy:2 G:py:2",
        "rows": "2:total_liabilities 2:total_assets:2"}]})
    assert lay.statement("BS").blocks() == [1, 2] and lay.statement("BS").cols("cy", 2) == [6]
    assert lay.statement("BS").rows == [(2, "total_liabilities", 1), (2, "total_assets", 2)]


def test_a_table_of_records_is_shown_as_its_head_a_statement_in_full(tmp_path):
    wb = openpyxl.Workbook()
    tb = wb.active
    tb.title = "Trial Bal"
    tb.append(["Ledger", "Debit", "Credit"])
    for i in range(320):
        tb.append([f"Ledger account number {i}", 1000 + i, None] if i % 3 else
                  [f"Ledger account number {i}", None, 2000 + i])
    notes = wb.create_sheet("Notes")
    for i in range(0, 640, 8):                       # heading, lines, a total, a gap
        _grid(notes, {i + 1: (f"Note {i // 8} heading of the schedule",),
                      i + 2: ("", "First line of the note", "", 100 + i, 90 + i),
                      i + 3: ("", "Second line of the note", "", 200 + i),
                      i + 4: ("", "Third line of the note", "", "", 80 + i),
                      i + 5: ("", "", "", 300 + i, 170 + 2 * i), i + 6: ("", "Total", "", 300 + i, 170 + 2 * i)})
    p = str(tmp_path / "tables.xlsx")
    wb.save(p)
    views = {v.title: v for v in layout_ai._sheet_views(layout_ai.open_book(p))}
    size = lambda v: sum(len(l) + 1 for l in v.lines)
    assert layout_ai._TABLE_MIN < size(views["Trial Bal"]) < layout_ai._SHEET_CAP
    assert layout_ai._TABLE_MIN < size(views["Notes"]) < layout_ai._SHEET_CAP
    assert views["Trial Bal"].partial and not views["Notes"].partial
    text = describe_workbook(p)
    assert "Ledger account number 300" not in text and "Note 79 heading" in text


# ---------------------------------------------------------------- JSON round trip
def test_layout_round_trips_through_json(tmp_path):
    """The wizard caches a layout as JSON: what comes back reads the same
    figures, notes and findings as the layout that was stored."""
    from extraction.layout import Layout
    p = build(tmp_path)
    lay = laid(p, ANSWER)
    back = Layout.from_dict(json.loads(json.dumps(lay.to_dict())))
    assert back == lay
    assert back.statement("BS").rows_with("total_assets") == [(14, 1)]
    assert lines(read_statements(p, back)) == lines(read_statements(p, lay))
    assert flatten_notes(read_notes(p, back)) == flatten_notes(read_notes(p, lay))
    st, notes = read_statements(p, back), read_notes(p, back)
    assert codes(verify(p, back, st, notes)) == codes(read_all(p, ANSWER)[3])
    failed = laid(p, "not json")
    assert Layout.from_dict(json.loads(json.dumps(failed.to_dict()))) == failed
    with pytest.raises(TypeError):
        Layout.from_dict({**lay.to_dict(), "from_another_version": 1})

"""Extraction beyond the exact Syed layout: variant headers, no year in the
column headers, and the clean downloadable template."""

import os
from decimal import Decimal

import openpyxl
import pytest

from extraction.excel import extract_statements
from extraction.template import build_template, template_version, TEMPLATE_VERSION


def _wb(tmp_path, name, sheet_title, header, rows, title_row=True):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet(sheet_title)
    r0 = 1
    if title_row:
        ws.cell(1, 1, "Some Company Pvt Ltd")
        r0 = 2
    for c, h in enumerate(header, start=1):
        ws.cell(r0, c, h)
    for i, row in enumerate(rows, start=r0 + 1):
        for c, v in enumerate(row, start=1):
            ws.cell(i, c, v)
    p = tmp_path / name
    wb.save(p)
    return str(p)


def test_description_header_and_word_value_columns(tmp_path):
    """Header says 'Description' (not 'Particulars'); value columns say
    'Current Year'/'Previous Year' with no 4-digit years."""
    p = _wb(tmp_path, "a.xlsx", "Balance Sheet",
            ["Description", "Note", "Current Year", "Previous Year"],
            [["Share capital", 3, 51000000, 51000000],
             ["Reserves and surplus", 4, 41015000, 29154000],
             ["Trade receivables", 12, 372018000, 236950000]])
    res = extract_statements(p)
    assert res.meta["sections"] == {"BS": "Balance Sheet"}
    sc = res.find("BS", "share capital")
    assert sc.cy_value == 51000000 and sc.py_value == 51000000
    assert sc.cy_source.cell == "C3"           # coordinates still tracked


def test_position_based_value_columns(tmp_path):
    """No year and no 'current/previous' wording -> first two numeric columns
    right of the label are taken as current, previous (left to right)."""
    p = _wb(tmp_path, "b.xlsx", "Profit and Loss",
            ["Particulars", "Amount", "Amount"],
            [["Revenue from operations", 2448621000, 2464048000],
             ["Other income", 6879000, 1626000],
             ["Finance costs", 77200000, 64314000]])
    res = extract_statements(p)
    rev = res.find("PL", "revenue from operations")
    assert rev.cy_value == 2448621000 and rev.py_value == 2464048000


def test_statement_of_financial_position_alias(tmp_path):
    p = _wb(tmp_path, "c.xlsx", "Statement of Financial Position",
            ["Particulars", "31 March 2025", "31 March 2024"],
            [["Inventories", 286247000, 584227000]])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    assert res.find("BS", "inventories").cy_value == 286247000


# ---------------------------------------------------------------- template
def test_template_is_parser_ready(tmp_path):
    p = tmp_path / "template.xlsx"
    build_template().save(p)
    res = extract_statements(str(p))
    assert set(res.meta["sections"]) == {"BS", "PL", "CFS"}
    assert res.find("BS", "share capital").cy_value == 51000000
    assert res.find("PL", "revenue from operations").cy_value == 2448621000
    # every figure still carries a source coordinate
    for li in res.with_values():
        assert li.cy_source and li.cy_source.cell


def test_template_version_in_meta(tmp_path):
    p = tmp_path / "template.xlsx"
    build_template().save(p)
    assert template_version(str(p)) == TEMPLATE_VERSION


def test_label_fallback_right_of_particulars_column():
    """Indented layouts (real client: HPL) put 'Particulars' in one column and
    the line-item labels 1-2 columns further right; the extractor must find
    them (rightmost text left of the value columns), never emit unnamed rows."""
    import openpyxl, io
    from extraction.excel import extract_sheet
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "BS"
    ws["B2"] = "Particulars"; ws["E2"] = "Notes"
    ws["F2"] = "Figures as at the end of 31/03/2025"
    ws["G2"] = "Figures as at the end of 31/03/2024"
    ws["B3"] = "I"; ws["C3"] = "EQUITY AND LIABILITIES"          # section head
    ws["D4"] = "Share Capital"; ws["F4"] = 51000000; ws["G4"] = 51000000
    ws["D5"] = "Reserves & Surplus"; ws["F5"] = 41014809; ws["G5"] = 29154221
    items = extract_sheet(ws, "t.xlsx", "BS")
    labels = {i.label for i in items if i.cy_value is not None}
    assert "Share Capital" in labels and "Reserves & Surplus" in labels


def test_tieout_gate_golden_complete_and_detector_fires(tmp_path):
    """Gate proves completeness on the golden (nothing missed, no missing
    sections); with the captured-set emptied the detector flags every figure —
    the seam that guarantees a future extraction regression cannot pass."""
    import os
    from extraction.tieout import tieout_report, _scan_sheet
    from extraction.excel import _find_header_row
    import openpyxl
    REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    XLSX = os.path.join(REPO, "data", "clients", "U51909KA2021PTC153732",
                        "filings", "2024-25", "source",
                        "Syeds Modern rice mill Final FS FY 24-25 V7.xlsx")
    rep = tieout_report(XLSX)
    assert rep["complete"] is True
    assert rep["missing_sections"] == []
    assert {s["section"] for s in rep["sheets"]} == {"BS", "PL", "CFS"}
    # detector actually fires: same sheet, empty captured set -> every figure flagged
    wb = openpyxl.load_workbook(XLSX, data_only=True, read_only=True)
    ws = next(w for w in wb.worksheets if w.title == "BS")
    hr, lc = _find_header_row(ws)
    flagged = _scan_sheet(ws, "BS", set(), hr, lc)
    wb.close()
    assert len(flagged.missed) > 20


# -------------------------------------------- duplicate sheets + scale picks
def _multi_variant_wb(tmp_path, name="skynet.xlsx"):
    """A workbook shaped like the real 'Skynet' one: the same statement twice
    at different scales, plus a note sheet that matches the same aliases."""
    import openpyxl
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    for title, banner, cy_hdr, py_hdr, value in [
            ("Balance Sheet In Lakh", "(Figure in Lakhs)", "31 March 2023",
             "31 March 2022", 510),
            ("Balance Sheet ", "In Thousands", "31 March 2025",
             "31 March 2024", 51000),
            ("Profit And Loss", "In Thousands", "31 March 2025",
             "31 March 2024", 24486),
            ("Note BS-Liab", None, "31 March 2025", "31 March 2024", 99)]:
        ws = wb.create_sheet(title)
        if banner:
            ws.cell(1, 1, banner)
        ws.cell(2, 1, "Particulars"); ws.cell(2, 2, cy_hdr); ws.cell(2, 3, py_hdr)
        ws.cell(3, 1, "Share capital"); ws.cell(3, 2, value); ws.cell(3, 3, value)
    p = tmp_path / name
    wb.save(p)
    return str(p)


def test_section_sheet_candidates_lists_duplicate_variants(tmp_path):
    """Both Balance Sheet variants are offered (first-match would hide one),
    each with its declared scale and year headers; note sheets are not."""
    from extraction.excel import section_sheet_candidates
    cands = section_sheet_candidates(_multi_variant_wb(tmp_path))
    assert [c["sheet"] for c in cands["BS"]] == ["Balance Sheet In Lakh",
                                                  "Balance Sheet "]
    assert [c["factor"] for c in cands["BS"]] == [100000, 1000]
    assert cands["BS"][1]["years"] == [2025, 2024]
    assert [c["sheet"] for c in cands["PL"]] == ["Profit And Loss"]
    assert cands["CFS"] == []


def test_overrides_pick_sheet_and_scale_to_rupees(tmp_path):
    """The CS's pick wins over first-match, its scale converts to absolute
    rupees, and a section marked absent is skipped entirely."""
    p = _multi_variant_wb(tmp_path)
    plain = extract_statements(p)
    assert plain.meta["sections"]["BS"] == "Balance Sheet In Lakh"   # first-match
    assert plain.find("BS", "share capital").cy_value == 510

    res = extract_statements(p, {"BS": {"sheet": "Balance Sheet ", "scale": 1000},
                                 "PL": {"sheet": "Profit And Loss", "scale": 1000},
                                 "CFS": {"sheet": None, "scale": 1}})
    assert res.meta["sections"] == {"BS": "Balance Sheet ", "PL": "Profit And Loss"}
    sc = res.find("BS", "share capital")
    assert sc.cy_value == 51000 * 1000 and sc.py_value == 51000 * 1000
    assert sc.cy_source.sheet == "Balance Sheet " and sc.cy_source.cell == "B3"
    # scale 1 leaves the figures exactly as written
    assert extract_statements(p, {"BS": {"sheet": "Balance Sheet ", "scale": 1}}) \
        .find("BS", "share capital").cy_value == 51000


def test_tieout_reports_skipped_section_as_missing(tmp_path):
    """A section the CS marked 'not in this workbook' shows up in
    missing_sections — the gate still scans only the chosen sheets."""
    from extraction.tieout import tieout_report
    rep = tieout_report(_multi_variant_wb(tmp_path),
                        {"BS": {"sheet": "Balance Sheet ", "scale": 1000},
                         "PL": {"sheet": "Profit And Loss", "scale": 1},
                         "CFS": {"sheet": None, "scale": 1}})
    assert rep["missing_sections"] == ["CFS"]
    assert {s["sheet"] for s in rep["sheets"]} == {"Balance Sheet ",
                                                   "Profit And Loss"}
    assert rep["complete"] is True


def test_the_statement_sheet_says_which_year_it_is(tmp_path):
    """HPL's 2024-25 filing holds a workbook headed 31 March 2024 and Yuken's
    holds one headed 31 March 2026. Read the year off the statement sheet so
    generation can refuse to tag a different year's figures (the arithmetic
    all ties — only the date betrays it)."""
    import openpyxl
    from extraction.excel import extract_statements
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    ws = wb.create_sheet("Balance Sheet")
    ws["A1"] = "Balance Sheet as at 31st March, 2024"
    ws["A2"] = "Particulars"; ws["B2"] = "31.03.2024"; ws["C2"] = "31.03.2023"
    ws["A3"] = "Share capital"; ws["B3"] = 1000000; ws["C3"] = 1000000
    p = tmp_path / "y.xlsx"; wb.save(str(p))
    assert extract_statements(str(p)).meta["years"] == {"BS": 2024}


def test_a_bare_fy_label_is_not_a_statement_date(tmp_path):
    """'FY 2024-25' is a label, not a date: never guessed into 2024 (which
    would wrongly flag a correct 31-03-2025 workbook)."""
    import openpyxl
    from extraction.excel import extract_statements
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    ws = wb.create_sheet("Balance Sheet")
    ws["A1"] = "Balance Sheet FY 2024-25"
    ws["A2"] = "Particulars"; ws["B2"] = "Current Year"; ws["C2"] = "Previous Year"
    ws["A3"] = "Share capital"; ws["B3"] = 1000000; ws["C3"] = 1000000
    p = tmp_path / "fy.xlsx"; wb.save(str(p))
    assert extract_statements(str(p)).meta["years"].get("BS") is None


def test_tieout_reports_missing_statement_sections(tmp_path):
    """A workbook with only a Balance Sheet must report PL + CFS as not
    detected — a blind spot is surfaced, never silent."""
    import openpyxl
    from extraction.tieout import tieout_report
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Balance Sheet"
    ws["A2"] = "Particulars"
    ws["B2"] = "Figures as at the end of 31/03/2025"
    ws["C2"] = "Figures as at the end of 31/03/2024"
    ws["A3"] = "Share Capital"; ws["B3"] = 51000000; ws["C3"] = 51000000
    p = tmp_path / "bs_only.xlsx"; wb.save(str(p))
    rep = tieout_report(str(p))
    assert rep["missing_sections"] == ["CFS", "PL"]
    assert rep["complete"] is True                    # what WAS found is complete


# ------------------------------------- display-scaled sheets + inner columns
def test_display_divisor_reads_excel_thousands_formats():
    from extraction.excel import display_divisor
    assert display_divisor("#,##0,") == 1000            # shows 303,975 for 303,974,723
    assert display_divisor("#,##0.0,,") == 1000000
    assert display_divisor('#,##0,"K"') == 1000
    for plain in ("General", "#,##0", "0.00_);\\(0.00\\)",
                  '_(* #,##0.00_);_(* \\(#,##0.00\\);_(* "-"_);_(@_)'):
        assert display_divisor(plain) == 1


def _skynet_shaped_wb(tmp_path):
    """Real 'Skynet' layout: headed 'In Thousands' but cells store full rupees
    (Excel format '#,##0,'); outline letters in the Particulars column, labels
    further right; line items in an UNHEADED column left of the CY year column
    (which holds only subtotals); a CY − PY working column; the notes table
    under the statement on the same sheet."""
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Balance Sheet "
    ws["A1"] = "Balance Sheet as at 31st March, 2025          In Thousands"
    ws["A2"] = "Particulars"; ws["F2"] = "As at"; ws["G2"] = "As at"
    ws["D3"] = "Note No."; ws["F3"] = "31.03.2025"; ws["G3"] = "31.03.2024"
    rows = [("A", "Shareholders' Funds", None, None, None, None),
            (None, "Share Capital", "B", 100000000, None, 100000000),
            (None, "Reserves And Surplus", "C", -147911945.24, None, -270687281.35),
            (None, None, None, None, -47911945.24, -170687281.35),
            ("B", "Current Liabilities", "E", None, None, None),
            (None, "Trade Payables", None, 2379073839.22, None, 2087590069.35),
            (None, "Other Current Liabilities", None, 2478936174.07, None, 2356150272.57),
            (None, None, None, None, 4858010013.29, 4443740341.92)]
    for i, (mark, label, note, inner, total, py) in enumerate(rows, start=4):
        ws.cell(i, 1, mark); ws.cell(i, 3, label); ws.cell(i, 4, note)
        for col, v in ((5, inner), (6, total), (7, py)):
            if v is not None:
                ws.cell(i, col, v).number_format = "#,##0,"
        cy = inner if inner is not None else total
        if cy is not None and py is not None:
            ws.cell(i, 8, cy - py)                       # working column
    ws.cell(14, 3, "Particulars"); ws.cell(14, 6, "31.03.2025")   # notes table
    ws.cell(15, 3, "Equity shares of Rs 10"); ws.cell(15, 5, 100000000)
    p = tmp_path / "skynet_shaped.xlsx"; wb.save(p)
    return str(p)


def test_display_scaled_sheet_is_read_as_rupees(tmp_path):
    from extraction.excel import section_sheet_candidates
    c = section_sheet_candidates(_skynet_shaped_wb(tmp_path))["BS"][0]
    assert c["factor"] == 1000 and c["display_divisor"] == 1000
    assert c["suggested"] == 1                          # never x1000 these cells


def test_inner_amount_column_labels_and_statement_boundary(tmp_path):
    p = _skynet_shaped_wb(tmp_path)
    res = extract_statements(p, {"BS": {"sheet": "Balance Sheet ", "scale": 1}})
    sc = res.find("BS", "share capital")
    assert sc.cy_value == 100000000 and sc.cy_source.cell == "E5"   # inner column
    assert sc.py_value == 100000000 and sc.py_source.cell == "G5"
    sub = [li for li in res.line_items if li.row == 7][0]
    assert sub.cy_value == Decimal("-47911945.24") and sub.cy_source.cell == "F7"
    labels = [li.label for li in res.line_items]
    assert "Shareholders' Funds" in labels and "A" not in labels and "B" not in labels
    assert "Equity shares of Rs 10" not in labels       # notes table excluded


def test_tieout_scans_every_body_column_and_names_extra_columns(tmp_path):
    """The gate scans every amount column of the statement body — a figure
    extraction never read can't hide in a column it didn't choose — and lists
    figures right of the statement (here a CY − PY working column)."""
    import openpyxl
    from extraction.tieout import tieout_report
    p = _skynet_shaped_wb(tmp_path)
    ov = {"BS": {"sheet": "Balance Sheet ", "scale": 1}}
    rep = tieout_report(p, ov)
    sh = rep["sheets"][0]
    assert rep["complete"] and sh["scanned_cols"] == ["E", "F", "G"]
    assert sh["extra_cols"] == [{"col": "H", "count": 6, "kind": "difference"}]
    # a second unheaded amount column further in is NOT read -> must be a miss
    wb = openpyxl.load_workbook(p); ws = wb.active
    ws["B6"] = 5000000; wb.save(p)
    rep = tieout_report(p, ov)
    assert not rep["complete"]
    assert {"cell": "B6", "value": "5000000"} in rep["sheets"][0]["missed"]


SKYNET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "data", "clients", "U51909KA2015PTC085050", "filings", "2024-25",
                      "uploads")


@pytest.mark.skipif(not os.path.isdir(SKYNET), reason="client files not present")
def test_real_skynet_workbook_matches_its_accepted_filing():
    """E2E blocker: the 'In Thousands' sheets store rupees, CY items sit in an
    unheaded column. With the suggested scale, the current-year figures equal
    the MCA-accepted filing's values (rounded to '000)."""
    from extraction.excel import section_sheet_candidates
    from engine.load import parse_instance
    from engine.profile import _round_thousands
    xlsx = next(os.path.join(SKYNET, f) for f in os.listdir(SKYNET)
                if f.startswith("financials_") and f.endswith(".xlsx"))
    xml = next((os.path.join(SKYNET, f) for f in os.listdir(SKYNET)
                if f.startswith("reference_xml_") and f.endswith(".xml")), None)
    if xml is None:                    # older layout: the accepted year was named last_year_xml_
        xml = next(os.path.join(SKYNET, f) for f in os.listdir(SKYNET)
                   if f.startswith("last_year_xml_"))
    cands = section_sheet_candidates(xlsx)
    pick = {sec: next(c for c in cands[sec] if 2025 in c["years"]) for sec in ("BS", "PL")}
    assert all(c["suggested"] == 1 for c in pick.values())
    # the FY 2024-25 cash flow is the sheet named "AnnxA" — found by its
    # headings (14 of its 20 figures equal the accepted filing's cash flow)
    cfs = [c for c in cands["CFS"] if 2025 in c["years"]]
    assert [(c["sheet"], c["detected"]) for c in cfs] == [("AnnxA", "contents")]
    res = extract_statements(xlsx, {**{sec: {"sheet": c["sheet"], "scale": c["suggested"]}
                                       for sec, c in pick.items()},
                                    "CFS": {"sheet": None, "scale": 1}})
    _, ctx, _, facts, _ = parse_instance(xml)
    nondim = {c.id for c in ctx if not c.dims}
    filed = set()
    for f in facts:
        if f.context_id in nondim:
            try:
                filed.add(int(float(f.value)))
            except (TypeError, ValueError):
                pass
    cy = [li.cy_value for li in res.line_items if li.cy_value]
    assert len(cy) >= 30
    assert sum(_round_thousands(v) in filed for v in cy) / len(cy) >= 0.85   # 36/40 today


# ------------------------------------------------ labels wrapped over two rows
def _li(row, label, cy=None, py=None, section="PL"):
    from extraction.model import LineItem, SourceRef
    return LineItem(label=label, section=section, cy_value=cy, py_value=py, row=row,
                    cy_source=SourceRef("t.xlsx", section, f"E{row}") if cy is not None else None)


def test_wrapped_labels_join_onto_the_row_with_the_figures():
    """Audit HIGH: Syeds' '…Work-in-progress' / 'and Stock-in-Trade' split
    sent 297,980,292 to the wrong element; HPL's 'Profit before Exceptional
    Extraordinary' / 'Items and tax (III-IV)' became ExtraordinaryItems."""
    from extraction.excel import merge_wrapped_labels, label_key
    D = Decimal
    out = merge_wrapped_labels([
        _li(19, "Changes in inventories of finished goods, Work-in-progress", D(0), D(0)),
        _li(20, "and Stock-in-Trade", D("297980291.94"), D(-21282845)),
        _li(21, "Employee benefits expense", D(1500000), D(1379800))])
    assert [li.label for li in out] == [
        "Changes in inventories of finished goods, Work-in-progress and Stock-in-Trade",
        "Employee benefits expense"]
    assert out[0].cy_value == D("297980291.94") and out[0].cy_source.cell == "E20"

    out = merge_wrapped_labels([_li(23, "Profit before Exceptional Extraordinary"),
                                _li(24, "Items and tax ( III-IV )", D(58000), D(4783400))])
    assert out[0].label == "Profit before Exceptional Extraordinary Items and tax ( III-IV )"

    out = merge_wrapped_labels([_li(28, "Profit before tax", D(5), D(6)), _li(29, "(III-IV)")])
    assert len(out) == 1 and out[0].label == "Profit before tax (III-IV)"

    # the taxonomy as oracle: the two rows together ARE a taxonomy label
    known = {label_key("Changes in inventories of finished goods, work-in-progress "
                       "and stock-in-trade"), label_key("Total assets")}
    out = merge_wrapped_labels([_li(15, "Changes in inventories of Finished Goods", D(-1789133)),
                                _li(16, "Work-in-Progress and Stock-in-Trade", D(0))], known)
    assert len(out) == 1 and out[0].cy_value == D(-1789133)


def test_wrapped_label_guards_keep_separate_lines_apart():
    from extraction.excel import merge_wrapped_labels, label_key
    D = Decimal
    known = {label_key("Total assets")}
    # a liabilities total followed by the ASSETS heading is not "Total assets"
    rows = [_li(24, "TOTAL", D(1068440805), section="BS"), _li(25, "ASSETS", section="BS")]
    assert len(merge_wrapped_labels(rows, known)) == 2
    # two lines that each carry figures are two lines
    rows = [_li(1, "Revenue from operations", D(10)), _li(2, "and other income", D(20))]
    assert len(merge_wrapped_labels(rows)) == 2
    # a heading ending ':' never joins the computed line below it
    rows = [_li(26, "Exceptional Items:"), _li(27, "Profit before tax (V-VI)", D(9))]
    assert len(merge_wrapped_labels(rows)) == 2
    # non-adjacent rows never join
    rows = [_li(5, "Profit before"), _li(7, "and tax (III-IV)", D(1))]
    assert len(merge_wrapped_labels(rows)) == 2


def test_statement_without_particulars_header_is_read(tmp_path):
    """HPL's cash flow has no 'Particulars' cell: one 'Amount(Rs.)' heading
    over the line items, subtotals in the unheaded column to its right, a
    single year, and a dated title row that must not pass for a year
    column."""
    import openpyxl
    from extraction.tieout import tieout_report
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Cash Flow"
    ws["B4"] = "Statement of Cash Flows"
    ws["B5"] = "For the Year Ending March 31, 2024"
    ws["D6"] = "Amount(Rs.)"
    ws["B7"] = "Cash Flows from Operating Activities"
    ws["C8"] = "Net Income"; ws["E8"] = -225687.85
    ws["C9"] = "Depreciation"; ws["D9"] = 548443.84
    ws["C10"] = "Differed Tax"; ws["D10"] = 283688
    ws["E11"] = 606443.99
    ws["B12"] = "Net Cash from Operating Activities"; ws["E12"] = 606443.99
    p = tmp_path / "cfs.xlsx"; wb.save(p)
    res = extract_statements(str(p))
    got = {li.label: (li.cy_value, li.cy_source.cell, li.py_value)
           for li in res.line_items if li.has_value() and li.label}
    assert got["Depreciation"] == (Decimal("548443.84"), "D9", None)
    assert got["Net Income"] == (Decimal("-225687.85"), "E8", None)
    assert got["Net Cash from Operating Activities"][1] == "E12"
    rep = tieout_report(str(p))
    assert rep["complete"] and rep["sheets"][0]["scanned_cols"] == ["D", "E"]


HPL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "data", "clients", "U51101KA1973PLC002373", "filings", "2023-24",
                   "uploads")


@pytest.mark.skipif(not os.path.isdir(HPL), reason="client files not present")
def test_real_hpl_statements_match_its_accepted_filing():
    """HPL (files in actual rupees): every BS and P&L figure, and the cash
    flow that used to be skipped, equal the MCA-accepted filing's values."""
    from decimal import ROUND_HALF_UP
    from engine.load import parse_instance
    xlsx = next(os.path.join(HPL, f) for f in os.listdir(HPL)
                if f.startswith("financials_") and f.endswith(".xlsx"))
    xml = next(os.path.join(HPL, f) for f in os.listdir(HPL) if f.startswith("last_year_xml_"))
    _, ctx, _, facts, _ = parse_instance(xml)
    nondim = {c.id for c in ctx if not c.dims}
    filed = set()
    for f in facts:
        if f.context_id in nondim:
            try:
                filed.add(int(Decimal(str(f.value))))
            except Exception:
                pass
    res = extract_statements(xlsx)
    for sec, floor in (("BS", 1.0), ("PL", 1.0), ("CFS", 0.65)):
        v = [int(li.cy_value.quantize(Decimal(1), ROUND_HALF_UP))
             for li in res.line_items if li.section == sec and li.cy_value]
        assert v and sum(x in filed for x in v) / len(v) >= floor, sec


# ------------------------------------------ no silent "complete" (audit #2)
def _t_format_bs(tmp_path):
    """Old Schedule VI 'T' balance sheet: liabilities left, assets right,
    both blocks dated 2025 / 2024."""
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Balance Sheet"
    for c, h in enumerate(("Particulars", "31.03.2025", "31.03.2024", None,
                           "Particulars", "31.03.2025", "31.03.2024"), 1):
        ws.cell(1, c, h)
    for r, (l, a, b, l2, a2, b2) in enumerate([
            ("Share capital", 100000, 100000, "Fixed assets", 150000, 120000),
            ("Reserves", 50000, 20000, "Inventories", 30000, 40000),
            ("Trade payables", 30000, 40000, None, None, None)], start=2):
        for c, v in enumerate((l, a, b, None, l2, a2, b2), 1):
            if v is not None:
                ws.cell(r, c, v)
    p = tmp_path / "t_format.xlsx"; wb.save(p)
    return str(p)


def test_side_by_side_balance_sheet_is_read_both_sides(tmp_path):
    """Old Schedule VI 'T' balance sheet: the comparative is the newest OLDER
    year (a second '2025' column is another block), and the right block —
    its own labels and year columns — is read as more balance-sheet lines.
    If a right block has no labels to read, its figures count as missed:
    never a silent 'complete'."""
    import openpyxl
    from extraction.tieout import tieout_report
    p = _t_format_bs(tmp_path)
    res = extract_statements(p)
    sc = res.find("BS", "share capital")
    assert sc.cy_source.cell == "B2" and sc.py_source.cell == "C2"
    fa = res.find("BS", "fixed assets")
    assert fa.cy_value == 150000 and fa.cy_source.cell == "F2" and fa.py_source.cell == "G2"
    assert tieout_report(p)["complete"]
    wb = openpyxl.load_workbook(p); ws = wb.active
    for r in range(1, 4):
        ws.cell(r, 5).value = None                     # right block: no heading, no labels
    wb.save(p)
    rep = tieout_report(p)
    assert not rep["complete"]
    assert {"F2", "G2"} <= {m["cell"] for m in rep["sheets"][0]["missed"]}


def test_formulas_without_saved_results_are_not_read_as_empty(tmp_path):
    """A workbook written by a tool that doesn't calculate stores formulas
    with no result; read as values they look empty. The gate names them."""
    import openpyxl
    from extraction.tieout import tieout_report
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Balance Sheet"
    ws["A1"] = "Particulars"; ws["B1"] = "31 March 2025"; ws["C1"] = "31 March 2024"
    ws["A2"] = "Share capital"; ws["B2"] = "=100000"; ws["C2"] = "=100000"
    ws["A3"] = "Reserves"; ws["B3"] = "=50000"; ws["C3"] = "=20000"
    p = tmp_path / "uncached.xlsx"; wb.save(p)          # openpyxl saves no results
    rep = tieout_report(str(p))
    assert not rep["complete"]
    assert {"B2", "C2", "B3", "C3"} <= set(rep["sheets"][0]["uncached"])


# -------------------------------------- statements found by their contents
def _statements_wb(tmp_path, name, layout):
    """BS / PL / CFS blocks, laid out as {sheet title: [blocks]} with
    optional rows above each header (layout[title] = (pad, [sections]))."""
    import openpyxl
    blocks = {
        "BS": [("EQUITY AND LIABILITIES", None, None), ("Share capital", 100, 90),
               ("Trade payables", 50, 40), ("TOTAL", 150, 130), ("ASSETS", None, None),
               ("Inventories", 70, 60), ("Cash and cash equivalents", 80, 70),
               ("TOTAL", 150, 130)],
        "PL": [("Revenue from operations", 500, 400), ("Total expenses", 450, 380),
               ("Profit before tax", 50, 20), ("Profit for the period", 40, 15)],
        "CFS": [("Cash flows from operating activities", None, None), ("Net cash from operating", 30, 10),
                ("Cash flows from investing activities", None, None), ("Purchase of assets", -20, -5),
                ("Net increase in cash", 10, 5)]}
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    for title, (pad, secs) in layout.items():
        ws = wb.create_sheet(title); r = 1
        for sec in secs:
            for k in range(pad):
                ws.cell(r, 1, f"Company line {k}"); r += 1
            ws.cell(r, 1, "Particulars"); ws.cell(r, 2, "31 March 2025"); ws.cell(r, 3, "31 March 2024")
            r += 1
            for label, cy, py in blocks[sec]:
                ws.cell(r, 1, label)
                if cy is not None:
                    ws.cell(r, 2, cy); ws.cell(r, 3, py)
                r += 1
            r += 2
    p = tmp_path / name; wb.save(p)
    return str(p)


def test_statements_on_unnamed_sheets_are_found_by_their_headings(tmp_path):
    from extraction.excel import section_sheet_candidates
    p = _statements_wb(tmp_path, "names.xlsx", {"Sheet1": (0, ["BS"]), "Sheet2": (0, ["PL"]),
                                                "Sheet3": (0, ["CFS"])})
    res = extract_statements(p)
    assert res.meta["sections"] == {"BS": "Sheet1", "PL": "Sheet2", "CFS": "Sheet3"}
    assert res.find("PL", "revenue from operations").cy_value == 500
    c = section_sheet_candidates(p)
    assert c["BS"][0]["sheet"] == "Sheet1" and c["BS"][0]["detected"] == "contents"


def test_header_below_a_long_address_block_is_found(tmp_path):
    p = _statements_wb(tmp_path, "deep.xlsx", {"Balance Sheet": (25, ["BS"])})
    assert extract_statements(p).find("BS", "share capital").cy_value == 100


def test_one_sheet_holding_all_three_statements(tmp_path):
    from extraction.tieout import tieout_report
    p = _statements_wb(tmp_path, "all.xlsx", {"Financial Statements": (2, ["BS", "PL", "CFS"])})
    res = extract_statements(p)
    assert set(res.meta["sections"]) == {"BS", "PL", "CFS"}
    assert res.find("BS", "share capital").cy_value == 100
    assert res.find("PL", "profit before tax").cy_value == 50
    assert res.find("CFS", "purchase of assets").cy_value == -20
    assert "revenue from operations" not in {li.norm_label for li in res.line_items
                                             if li.section == "BS"}
    rep = tieout_report(p)
    assert rep["complete"] and not rep["missing_sections"]


def test_any_sheet_can_be_assigned_to_a_statement(tmp_path):
    """The CS's pick wins whatever the sheet is called."""
    p = _statements_wb(tmp_path, "odd.xlsx", {"FS-2025 final": (0, ["BS"])})
    res = extract_statements(p, {"BS": {"sheet": "FS-2025 final", "scale": 1}})
    assert res.meta["sections"] == {"BS": "FS-2025 final"}

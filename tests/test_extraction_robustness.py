"""Extraction beyond the exact Syed layout: variant headers, no year in the
column headers, and the clean downloadable template."""

import openpyxl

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
    from extraction.excel import _find_header_row, _value_columns, _year_columns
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
    cy, py = _value_columns(ws, hr, lc)
    flagged = _scan_sheet(ws, "BS", set(), cy, py, hr, _year_columns(ws, hr))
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

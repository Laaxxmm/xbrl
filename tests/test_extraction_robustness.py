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

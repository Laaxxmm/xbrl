"""Phase B extraction hardening tests (B1-B9).Synthetic Excel workbooks built with openpyxl test each extraction scenario:
- Standard layout (like the golden client)
- Tally-style layout
- Merged header cells
- Non-standard header labels
- 3-column layout (consolidated + standalone)
- Hindi headers
- Structural label detection
- Confidence scoring
- Extraction report"""

import openpyxl
from decimal import Decimal

from extraction.excel import (
    extract_statements, extraction_report,
    _find_header_row, _is_structural_label, _score_extraction_confidence,
    _merged_text, _is_note_sheet, _detect_tally_format, _value_columns,
    _is_numeric_column, detect_scale_hint,
)
from extraction.model import LineItem, parse_decimal


# ── Helpers ────────────────────────────────────────────────────────────────

def _wb(tmp_path, name, sheets):
    """Create a workbook with multiple sheets. Each sheet is a dict:
    {"title": str, "header": [str,...], "rows": [[...],...],
     "merges": [(min_row, max_row, min_col, max_col),...],
     "title_row": bool}
    """
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for spec in sheets:
        ws = wb.create_sheet(spec["title"])
        r0 = 1
        if spec.get("title_row", True):
            ws.cell(1, 1, "Some Company Pvt Ltd")
            r0 = 2
        for c, h in enumerate(spec.get("header", []), start=1):
            ws.cell(r0, c, h)
        for i, row in enumerate(spec.get("rows", []), start=r0 + 1):
            for c, v in enumerate(row, start=1):
                ws.cell(i, c, v)
        for mr in spec.get("merges", []):
            ws.merge_cells(start_row=mr[0], start_column=mr[2],
                           end_row=mr[1], end_column=mr[3])
    p = tmp_path / name
    wb.save(p)
    return str(p)


def _bs_sheet(header, rows, **kw):
    return {"title": "Balance Sheet", "header": header,
            "rows": rows, **kw}


def _pl_sheet(header, rows, **kw):
    return {"title": "Profit and Loss", "header": header,
            "rows": rows, **kw}


# ── B1: Multi-strategy header detection ────────────────────────────────────

def test_standard_layout(tmp_path):
    """Standard 'Particulars' header with year columns."""
    p = _wb(tmp_path, "std.xlsx", [
        _bs_sheet(["Particulars", "Note", "31 March 2025", "31 March 2024"],
                  [["Share capital", 3, 51000000, 51000000],
                   ["Reserves and surplus", 4, 41015000, 29154000],
                   ["Trade receivables", 12, 372018000, 236950000]]),
    ])
    res = extract_statements(p)
    assert res.meta["sections"] == {"BS": "Balance Sheet"}
    sc = res.find("BS", "share capital")
    assert sc.cy_value == 51000000 and sc.py_value == 51000000
    assert sc.cy_source.cell == "C3"


def test_description_header(tmp_path):
    """Header says 'Description' (not 'Particulars')."""
    p = _wb(tmp_path, "desc.xlsx", [
        _bs_sheet(["Description", "Note", "Current Year", "Previous Year"],
                  [["Share capital", 3, 51000000, 51000000],
                   ["Reserves and surplus", 4, 41015000, 29154000]]),
    ])
    res = extract_statements(p)
    assert res.meta["sections"] == {"BS": "Balance Sheet"}
    assert res.find("BS", "share capital").cy_value == 51000000


def test_hindi_header(tmp_path):
    """B1: Hindi header 'विवरण' is recognized."""
    p = _wb(tmp_path, "hindi.xlsx", [
        _bs_sheet(["विवरण", "Note", "2025", "2024"],
                  [["Share capital", 1, 51000000, 51000000],
                   ["Trade receivables", 2, 372018000, 236950000]]),
    ])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    assert res.find("BS", "share capital").cy_value == 51000000


def test_schedule_header(tmp_path):
    """B1: 'Schedule' as header label is recognized."""
    p = _wb(tmp_path, "sched.xlsx", [
        _bs_sheet(["Schedule", "", "2025", "2024"],
                  [["Share capital", 51000000, 51000000],
                   ["Reserves", 41015000, 29154000]]),
    ])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]


def test_line_item_header(tmp_path):
    """B1: 'Line Item' as header label is recognized."""
    p = _wb(tmp_path, "li.xlsx", [
        _pl_sheet(["Line Item", "Amount (₹)", "Amount (₹)"],
                  [["Revenue from operations", 2448621000, 2464048000],
                   ["Other income", 6879000, 1626000]]),
    ])
    res = extract_statements(p)
    assert "PL" in res.meta["sections"]
    assert res.find("PL", "revenue from operations").cy_value == 2448621000


def test_details_header(tmp_path):
    """B1: 'Details' as header label is recognized."""
    p = _wb(tmp_path, "det.xlsx", [
        _bs_sheet(["Details", "2025", "2024"],
                  [["Cash and bank", 12345000, 9876000]]),
    ])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]


def test_column_content_fallback(tmp_path):
    """B1: No known header found; fallback to column with >60% text content."""
    ws_spec = {
        "title": "Balance Sheet",
        "header": [],  # no header
        "rows": [
            ["Column A text", 100, 200],
            ["Column A text", 300, 400],
            ["Column A text", 500, 600],
            ["Column A text", 700, 800],
            ["Column A text", 900, 1000],
            ["Column A text", 1100, 1200],
            ["Column A text", 1300, 1400],
            ["Column A text", 1500, 1600],
            ["Column A text", 1700, 1800],
            ["Column A text", 1900, 2000],
        ],
    }
    p = _wb(tmp_path, "fallback.xlsx", [ws_spec])
    res = extract_statements(p)
    # Should extract at least some items using the content-based fallback
    assert len(res.line_items) > 0


def test_tally_style_header_in_col_b(tmp_path):
    """B1: 'Particulars' in column B (index 2), not column A."""
    ws_spec = {
        "title": "Balance Sheet",
        "header": [],
        "rows": [
            ["", "Particulars", "", "", "", 100, 200],
            ["", "Share capital", "", "", "", 51000000, 51000000],
            ["", "Reserves", "", "", "", 41015000, 29154000],
        ],
    }
    p = _wb(tmp_path, "tally_col_b.xlsx", [ws_spec])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]


# ── B2: Merged-cell header handling ────────────────────────────────────────

def test_merged_header_cells(tmp_path):
    """B2: Multi-row merged header 'As at' / '31 March 2025' is read correctly."""
    ws_spec = {
        "title": "Balance Sheet",
        "header": [],
        "rows": [
            # Row 2: As at header (row 1 is title row from _wb)
            ["", "", "As at", "As at"],
            # Row 3: date
            ["", "", "31 March 2025", "31 March 2024"],
            # Row 4: header row
            ["Particulars", "Note", "", ""],
            # Data rows
            ["Share capital", 1, 51000000, 51000000],
            ["Reserves", 2, 41015000, 29154000],
        ],
        "merges": [(2, 3, 3, 3), (2, 3, 4, 4)],  # merge As at rows
    }
    p = _wb(tmp_path, "merged_hdr.xlsx", [ws_spec])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    sc = res.find("BS", "share capital")
    assert sc is not None and sc.cy_value == 51000000


def test_merged_label_cell(tmp_path):
    """B2: Merged label cell (e.g., 'Current Assets' spanning 2 rows) is read."""
    ws_spec = {
        "title": "Balance Sheet",
        "header": ["Particulars", "2025", "2024"],
        "rows": [
            ["Current Assets", 1000000, 800000],
            [None, 500000, 400000],  # continuation of merged cell
            ["Non-Current Assets", 2000000, 1500000],
        ],
        "merges": [(3, 4, 1, 1)],  # merge Current Assets over 2 rows (rows 3-4)
    }
    p = _wb(tmp_path, "merged_label.xlsx", [ws_spec])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    ca = res.find("BS", "current assets")
    assert ca is not None


# ── B3: Multi-column value detection ───────────────────────────────────────

def test_amount_indicators(tmp_path):
    """B3: 'Amount (₹)' and 'Rs.' headers are detected as value columns."""
    p = _wb(tmp_path, "amt_ind.xlsx", [
        _pl_sheet(["Particulars", "Amount (₹)", "Rs."],
                  [["Revenue from operations", 2448621000, 2464048000],
                   ["Other income", 6879000, 1626000]]),
    ])
    res = extract_statements(p)
    assert "PL" in res.meta["sections"]
    assert res.find("PL", "revenue from operations").cy_value == 2448621000


def test_indian_date_format_header(tmp_path):
    """B3: Date header '31.03.2025' (Indian date format) detected for year."""
    p = _wb(tmp_path, "indian_date.xlsx", [
        _bs_sheet(["Particulars", "Note", "31.03.2025", "31.03.2024"],
                  [["Inventories", 5, 286247000, 584227000],
                   ["Trade receivables", 8, 372018000, 236950000]]),
    ])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    inv = res.find("BS", "inventories")
    assert inv.cy_value == 286247000 and inv.py_value == 584227000


def test_three_column_layout(tmp_path):
    """B3: 3-column layout (consolidated + standalone + subsidiary) picks top 2."""
    p = _wb(tmp_path, "3col.xlsx", [
        _bs_sheet(["Particulars", "2025", "2024", "2023"],
                  [["Share capital", 51000000, 51000000, 50000000],
                   ["Reserves", 41015000, 29154000, 25000000],
                   ["Trade receivables", 372018000, 236950000, 200000000]]),
    ])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    sc = res.find("BS", "share capital")
    # 2025 (largest year) = CY, 2024 = PY
    assert sc.cy_value == 51000000
    assert sc.py_value == 51000000


def test_is_numeric_column(tmp_path):
    """B3: _is_numeric_column counts numeric cells correctly."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    for r in range(1, 6):
        ws.cell(r, 1, f"label {r}")
        ws.cell(r, 2, 100 * r)  # all numeric
        ws.cell(r, 3, f"text {r}")
    count = _is_numeric_column(ws, 2, 0, n=5)
    assert count == 5
    count_text = _is_numeric_column(ws, 3, 0, n=5)
    assert count_text == 0


# ── B4: Structural label detection ────────────────────────────────────────

class TestIsStructuralLabel:
    """B4: _is_structural_label correctly identifies structural rows."""

    def test_total(self):
        assert _is_structural_label("Total") is True

    def test_grand_total(self):
        assert _is_structural_label("Grand Total") is True

    def test_subtotal(self):
        assert _is_structural_label("Sub-Total") is True

    def test_letter_prefix(self):
        assert _is_structural_label("A. Equity and Liabilities") is True

    def test_paren_letter_prefix(self):
        assert _is_structural_label("(A) Shareholders' Funds") is True

    def test_roman_prefix(self):
        assert _is_structural_label("I. Current Assets") is True

    def test_paren_roman_prefix(self):
        assert _is_structural_label("(i) Trade Receivables") is True

    def test_number_prefix(self):
        assert _is_structural_label("1. Revenue from Operations") is True

    def test_current_assets(self):
        assert _is_structural_label("Current Assets") is True

    def test_non_current_liabilities(self):
        assert _is_structural_label("Non-Current Liabilities") is True

    def test_revenue_from_operations(self):
        assert _is_structural_label("Revenue From Operations") is True

    def test_other_income(self):
        assert _is_structural_label("Other Income") is True

    def test_finance_costs(self):
        assert _is_structural_label("Finance Costs") is True

    def test_equity_and_liabilities(self):
        assert _is_structural_label("Equity and Liabilities") is True

    def test_profit_before_tax(self):
        assert _is_structural_label("Profit Before Tax") is True

    def test_data_line_not_structural(self):
        assert _is_structural_label("Trade Receivables") is False

    def test_share_capital_not_structural(self):
        assert _is_structural_label("Share Capital") is False

    def test_inventories_not_structural(self):
        assert _is_structural_label("Inventories") is False

    def test_empty_label(self):
        assert _is_structural_label("") is False

    def test_none_label(self):
        assert _is_structural_label(None) is False


def test_structural_flag_on_line_items(tmp_path):
    """B4: LineItems from extraction carry is_structural=True for structural rows."""
    p = _wb(tmp_path, "struct.xlsx", [
        _bs_sheet(["Particulars", "2025", "2024"],
                  [["Current Assets", 1000000, 800000],
                   ["Trade Receivables", 500000, 400000],
                   ["Total Current Assets", 1500000, 1200000],
                   ["Non-Current Assets", 2000000, 1500000]]),
    ])
    res = extract_statements(p)
    ca = [li for li in res.line_items if "current assets" in li.label.lower()]
    # At least one structural row should be found
    structural = [li for li in ca if li.is_structural]
    assert len(structural) > 0
    # Trade Receivables should NOT be structural
    tr = res.find("BS", "trade receivables")
    assert tr is not None and not tr.is_structural


# ── B5: Note-sheet boundary detection ─────────────────────────────────────

def test_note_sheet_detection(tmp_path):
    """B5: Sheet named 'Notes to Accounts' is detected as a note sheet."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    # Primary statement
    ws1 = wb.create_sheet("Balance Sheet")
    ws1.cell(1, 1, "Particulars")
    ws1.cell(1, 2, "2025")
    ws1.cell(2, 1, "Share Capital")
    ws1.cell(2, 2, 51000000)
    # Note sheet with proper structure
    ws2 = wb.create_sheet("Notes to Accounts")
    ws2.cell(1, 1, "Particulars")
    ws2.cell(1, 2, "Amount")
    ws2.cell(2, 1, "Authorised capital")
    ws2.cell(2, 2, 10000000)
    ws2.cell(3, 1, "Issued capital")
    ws2.cell(3, 2, 51000000)
    p = tmp_path / "notes.xlsx"
    wb.save(p)
    res = extract_statements(str(p))
    # The note sheet should be extracted with section=NOTE
    note_items = [li for li in res.line_items if li.section == "NOTE"]
    assert len(note_items) > 0


def test_schedule_sheet_detection(tmp_path):
    """B5: Sheet named 'Schedule 1' is detected as a note sheet."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws1 = wb.create_sheet("Balance Sheet")
    ws1.cell(1, 1, "Particulars")
    ws1.cell(1, 2, "2025")
    ws1.cell(2, 1, "Share Capital")
    ws1.cell(2, 2, 51000000)
    ws2 = wb.create_sheet("Schedule 1")
    ws2.cell(1, 1, "Particulars")
    ws2.cell(1, 2, "Amount")
    ws2.cell(2, 1, "Item 1")
    ws2.cell(2, 2, 50000)
    ws2.cell(3, 1, "Item 2")
    ws2.cell(3, 2, 30000)
    p = tmp_path / "sched_note.xlsx"
    wb.save(p)
    res = extract_statements(str(p))
    note_items = [li for li in res.line_items if li.section == "NOTE"]
    assert len(note_items) > 0


def test_annexure_sheet_detection(tmp_path):
    """B5: Sheet named 'Annexure A' is detected as a note sheet."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws1 = wb.create_sheet("Balance Sheet")
    ws1.cell(1, 1, "Particulars")
    ws1.cell(1, 2, "2025")
    ws1.cell(2, 1, "Share Capital")
    ws1.cell(2, 2, 51000000)
    ws2 = wb.create_sheet("Annexure A")
    ws2.cell(1, 1, "Details")
    ws2.cell(2, 1, "Item 1")
    ws2.cell(2, 2, 50000)
    p = tmp_path / "annexure.xlsx"
    wb.save(p)
    res = extract_statements(str(p))
    note_items = [li for li in res.line_items if li.section == "NOTE"]
    assert len(note_items) > 0


# ── B6: Extraction confidence scoring ─────────────────────────────────────

def test_high_confidence(tmp_path):
    """B6: Normal data row with label and numeric values gets 'high'."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    ws.cell(1, 1, "Particulars")
    ws.cell(1, 2, "2025")
    ws.cell(1, 3, "2024")
    ws.cell(2, 1, "Share Capital")
    ws.cell(2, 2, 51000000)
    ws.cell(2, 3, 51000000)
    conf = _score_extraction_confidence(
        ws, 2, label_col=1, cy_col=2, py_col=3,
        label="Share Capital", cy=Decimal(51000000), py=Decimal(51000000))
    assert conf == "high"


def test_medium_confidence_short_label(tmp_path):
    """B6: Very short label (<3 chars) gets 'medium'."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    ws.cell(1, 1, "Particulars")
    ws.cell(1, 2, "2025")
    ws.cell(2, 1, "AB")
    ws.cell(2, 2, 100)
    conf = _score_extraction_confidence(
        ws, 2, label_col=1, cy_col=2, py_col=None,
        label="AB", cy=Decimal(100), py=None)
    assert conf == "medium"


def test_low_confidence_formula_error(tmp_path):
    """B6: Formula error (#N/A) in value cell gets 'low'."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    ws.cell(1, 1, "Particulars")
    ws.cell(1, 2, "2025")
    ws.cell(2, 1, "Some Label")
    ws.cell(2, 2, "#N/A")  # formula error as string
    conf = _score_extraction_confidence(
        ws, 2, label_col=1, cy_col=2, py_col=None,
        label="Some Label", cy=Decimal(0), py=None)
    assert conf == "low"


def test_medium_confidence_no_label_with_value(tmp_path):
    """B6: No label but has a value (subtotal) gets 'medium'."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    ws.cell(1, 1, "Particulars")
    ws.cell(1, 2, "2025")
    ws.cell(2, 2, 1500000)  # no label
    conf = _score_extraction_confidence(
        ws, 2, label_col=1, cy_col=2, py_col=None,
        label="", cy=Decimal(1500000), py=None)
    assert conf == "medium"


def test_confidence_on_extracted_items(tmp_path):
    """B6: Extracted LineItems carry the confidence field."""
    p = _wb(tmp_path, "conf.xlsx", [
        _bs_sheet(["Particulars", "2025", "2024"],
                  [["Share capital", 51000000, 51000000],
                   ["Trade receivables", 372018000, 236950000]]),
    ])
    res = extract_statements(p)
    for li in res.line_items:
        assert li.confidence in ("high", "medium", "low")
    # Data lines should be high confidence
    sc = res.find("BS", "share capital")
    assert sc.confidence == "high"


# ── B8: Tally export support ───────────────────────────────────────────────

def test_tally_format_detection(tmp_path):
    """B8: Tally-style layout is detected by _detect_tally_format."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    # Tally marker in first rows
    ws.cell(1, 1, "Tally Prime Report")
    ws.cell(2, 1, "Particulars")
    ws.cell(3, 1, "Share Capital")
    ws.cell(3, 6, 51000000)
    assert _detect_tally_format(ws) is True


def test_tally_layout_wide_columns(tmp_path):
    """B8: Tally layout with Particulars in col A and amounts in F-H."""
    ws_spec = {
        "title": "Balance Sheet",
        "header": [],
        "rows": [
            ["Particulars", "", "", "", "", "Amount", "Amount"],
            ["Share Capital", "", "", "", "", 51000000, 51000000],
            ["Reserves", "", "", "", "", 41015000, 29154000],
        ],
    }
    p = _wb(tmp_path, "tally_wide.xlsx", [ws_spec])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    sc = res.find("BS", "share capital")
    assert sc is not None and sc.cy_value == 51000000


def test_non_tally_not_detected(tmp_path):
    """B8: Normal layout is not detected as Tally."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    ws.cell(1, 1, "Balance Sheet")
    ws.cell(2, 1, "Particulars")
    ws.cell(2, 2, "2025")
    ws.cell(3, 1, "Share Capital")
    ws.cell(3, 2, 51000000)
    assert _detect_tally_format(ws) is False


# ── B9: Extraction report ─────────────────────────────────────────────────

def test_extraction_report(tmp_path):
    """B9: extraction_report returns the expected structure."""
    p = _wb(tmp_path, "report.xlsx", [
        _bs_sheet(["Particulars", "2025", "2024"],
                  [["Share capital", 51000000, 51000000],
                   ["Trade receivables", 372018000, 236950000]]),
        _pl_sheet(["Particulars", "2025", "2024"],
                  [["Revenue from operations", 2448621000, 2464048000],
                   ["Other income", 6879000, 1626000]]),
    ])
    report = extraction_report(p)
    assert "BS" in report["sheets_found"]
    assert "PL" in report["sheets_found"]
    assert report["items_per_section"]["BS"] == 2
    assert report["items_per_section"]["PL"] == 2
    assert report["confidence_distribution"]["high"] >= 2
    # All data rows should be high confidence, no issues
    assert len(report["issues"]) == 0


def test_extraction_report_with_issues(tmp_path):
    """B9: extraction_report flags sheets that can't be parsed."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    # Primary statement
    ws1 = wb.create_sheet("Balance Sheet")
    ws1.cell(1, 1, "Particulars")
    ws1.cell(1, 2, "2025")
    ws1.cell(2, 1, "Share Capital")
    ws1.cell(2, 2, 51000000)
    # Unparseable sheet
    ws2 = wb.create_sheet("Random Data")
    ws2.cell(1, 1, "Hello")
    ws2.cell(2, 1, "World")
    p = tmp_path / "with_issues.xlsx"
    wb.save(p)
    report = extraction_report(p)
    assert "BS" in report["sheets_found"]
    # The unparseable sheet should generate an issue
    assert any("Random Data" in i for i in report["issues"])


def test_extraction_report_confidence_distribution(tmp_path):
    """B9: Confidence distribution counts are correct."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Balance Sheet"
    ws.cell(1, 1, "Particulars")
    ws.cell(1, 2, "2025")
    ws.cell(1, 3, "2024")
    ws.cell(2, 1, "Share Capital")
    ws.cell(2, 2, 51000000)
    ws.cell(2, 3, 51000000)
    ws.cell(3, 1, "Reserves")
    ws.cell(3, 2, 41015000)
    ws.cell(3, 3, 29154000)
    p = tmp_path / "dist.xlsx"
    wb.save(p)
    report = extraction_report(p)
    # Both data rows should be high confidence
    assert report["confidence_distribution"]["high"] >= 2
    # Total should match
    total = sum(report["confidence_distribution"].values())
    assert total == report["items_per_section"]["BS"]


# ── Integration: existing tests still pass ─────────────────────────────────

def test_description_header_and_word_value_columns(tmp_path):
    """Header says 'Description' (not 'Particulars'); value columns say
    'Current Year'/'Previous Year' with no 4-digit years."""
    p = _wb(tmp_path, "a.xlsx", [
        _bs_sheet(["Description", "Note", "Current Year", "Previous Year"],
                  [["Share capital", 3, 51000000, 51000000],
                   ["Reserves and surplus", 4, 41015000, 29154000],
                   ["Trade receivables", 12, 372018000, 236950000]]),
    ])
    res = extract_statements(p)
    assert res.meta["sections"] == {"BS": "Balance Sheet"}
    sc = res.find("BS", "share capital")
    assert sc.cy_value == 51000000 and sc.py_value == 51000000
    assert sc.cy_source.cell == "C3"


def test_position_based_value_columns(tmp_path):
    """No year and no 'current/previous' wording -> first two numeric columns
    right of the label are taken as current, previous (left to right)."""
    p = _wb(tmp_path, "b.xlsx", [
        _pl_sheet(["Particulars", "Amount", "Amount"],
                  [["Revenue from operations", 2448621000, 2464048000],
                   ["Other income", 6879000, 1626000],
                   ["Finance costs", 77200000, 64314000]]),
    ])
    res = extract_statements(p)
    rev = res.find("PL", "revenue from operations")
    assert rev.cy_value == 2448621000 and rev.py_value == 2464048000


def test_statement_of_financial_position_alias(tmp_path):
    p = _wb(tmp_path, "c.xlsx", [
        _bs_sheet(["Particulars", "31 March 2025", "31 March 2024"],
                  [["Inventories", 286247000, 584227000]]),
    ])
    res = extract_statements(p)
    assert "BS" in res.meta["sections"]
    assert res.find("BS", "inventories").cy_value == 286247000


def test_template_is_parser_ready(tmp_path):
    """Template extraction still works."""
    from extraction.template import build_template
    p = tmp_path / "template.xlsx"
    build_template().save(p)
    res = extract_statements(str(p))
    assert set(res.meta["sections"]) == {"BS", "PL", "CFS"}
    assert res.find("BS", "share capital").cy_value == 51000000
    assert res.find("PL", "revenue from operations").cy_value == 2448621000
    for li in res.with_values():
        assert li.cy_source and li.cy_source.cell


def test_template_version_in_meta(tmp_path):
    from extraction.template import build_template, template_version, TEMPLATE_VERSION
    p = tmp_path / "template.xlsx"
    build_template().save(p)
    assert template_version(str(p)) == TEMPLATE_VERSION

"""
The clean Excel template — the reliable "fast path" (HANDOFF 1.4 / 4.7).

Real financial-statement workbooks vary wildly, so extraction on them is
best-effort. This template is the guaranteed path: a fixed layout the parser
always reads — a "Particulars" column, "Note", and current/previous-year
value columns — across Balance Sheet, Profit & Loss and Cash Flow sheets,
plus a _meta sheet carrying the template version.
"""

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

TEMPLATE_VERSION = "1.0"

_HEADER = ["Particulars", "Note", "Current year", "Previous year"]

_SHEETS = {
    "Balance Sheet": [
        ["(a) Share capital", 3, 51000000, 51000000],
        ["(b) Reserves and surplus", 4, 41015000, 29154000],
        ["(a) Long-term borrowings", 5, 648626000, 670245000],
        ["(a) Trade payables", 7, 48698000, 226764000],
        ["Tangible assets", 9, 62105000, 62466000],
        ["Inventories", 11, 286247000, 584227000],
        ["Trade receivables", 12, 372018000, 236950000],
        ["Cash and bank balances", 13, 22665000, 8538000],
    ],
    "Profit and Loss": [
        ["Revenue from operations", 16, 2448621000, 2464048000],
        ["Other income", 17, 6879000, 1626000],
        ["Cost of materials consumed", "", 0, 0],
        ["Employee benefits expense", 20, 1500000, 1380000],
        ["Finance costs", 21, 77200000, 64314000],
        ["Depreciation and amortisation expense", 22, 10913000, 4591000],
        ["Other expenses", 23, 0, 0],
    ],
    "Cash Flow": [
        ["Net profit before tax", "", 15274000, 16892000],
        ["Depreciation and amortisation", "", 10913000, 4591000],
        ["Finance costs", "", 77200000, 64314000],
    ],
}


def build_template() -> Workbook:
    """A parser-ready template workbook the CS fills in."""
    wb = Workbook()
    wb.remove(wb.active)

    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="2456C7")
    note_font = Font(italic=True, color="6B7280")

    for name, rows in _SHEETS.items():
        ws = wb.create_sheet(name)
        ws["A1"] = f"{name} — replace the example figures with your own"
        ws["A1"].font = note_font
        for col, head in enumerate(_HEADER, start=1):
            c = ws.cell(row=2, column=col, value=head)
            c.font = head_font
            c.fill = head_fill
            c.alignment = Alignment(horizontal="center")
        for r, row in enumerate(rows, start=3):
            for col, val in enumerate(row, start=1):
                ws.cell(row=r, column=col, value=val)
        for col, width in enumerate((46, 8, 18, 18), start=1):
            ws.column_dimensions[ws.cell(row=2, column=col).column_letter].width = width

    meta = wb.create_sheet("_meta")
    meta["A1"] = "template_version"
    meta["B1"] = TEMPLATE_VERSION
    meta["A2"] = "taxonomy"
    meta["B2"] = "C&I Taxonomy 2016"
    meta.sheet_state = "hidden"
    return wb


def template_version(path: str):
    """Read the template version from a workbook's _meta sheet, or None."""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        if "_meta" not in wb.sheetnames:
            return None
        ws = wb["_meta"]
        for r in range(1, (ws.max_row or 0) + 1):
            if ws.cell(r, 1).value == "template_version":
                return ws.cell(r, 2).value
        return None
    finally:
        wb.close()

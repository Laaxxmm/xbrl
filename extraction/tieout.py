"""
Extraction tie-out gate — proves completeness instead of hoping for it.

A financial statement is a self-checking document: every figure lives in a
year column. So after extraction we re-scan every year-headered column of
each statement sheet and demand that every non-zero figure was captured as
some line item's CY/PY value. Anything left over is reported cell-by-cell
("BS!I17 holds 4,58,88,009 we did not extract") — the direct answer to
"did we miss anything?".

Columns for years we deliberately do not file (prior-prior year comparatives)
are reported as informational, not as misses.
"""

from dataclasses import dataclass, field

import openpyxl
from openpyxl.utils import get_column_letter

from extraction.excel import (extract_statements, _find_header_row,
                              _year_columns, _value_columns)
from extraction.model import parse_decimal


@dataclass
class SheetTieout:
    sheet: str
    section: str
    scanned_cols: list                  # column letters checked cell-by-cell
    missed: list = field(default_factory=list)      # [{cell, value}]
    ignored_year_cols: list = field(default_factory=list)  # [{col, year}]


def _scan_sheet(ws, section, captured, cy_col, py_col, header_row, year_cols):
    """Scan the CY/PY columns of one sheet against the captured-cell set."""
    checked = [c for c in (cy_col, py_col) if c]
    rep = SheetTieout(
        sheet=ws.title, section=section,
        scanned_cols=[get_column_letter(c) for c in checked],
        ignored_year_cols=[{"col": get_column_letter(c), "year": y}
                           for c, y in year_cols if c not in checked])
    for r in range(header_row + 1, ws.max_row + 1):
        for c in checked:
            v = parse_decimal(ws.cell(r, c).value)
            if v is None or v == 0:
                continue                       # blanks/zeros carry no risk
            cell = f"{get_column_letter(c)}{r}"
            if (ws.title, cell) not in captured:
                rep.missed.append({"cell": cell, "value": str(v)})
    return rep


def tieout_report(xlsx_path: str, overrides=None) -> dict:
    """{"complete": bool, "sheets": [SheetTieout-as-dict]} for the workbook's
    statement sheets. complete=True == every non-zero figure in every CY/PY
    column of every detected statement sheet was extracted. overrides (see
    extract_statements) scopes the scan to the sheets the CS picked; a section
    they marked absent shows up in missing_sections."""
    result = extract_statements(xlsx_path, overrides)
    captured = set()
    for li in result.line_items:
        for src in (li.cy_source, li.py_source):
            if src is not None and src.cell:
                captured.add((src.sheet, src.cell))

    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    sheets = []
    try:
        by_title = {ws.title: ws for ws in wb.worksheets}
        for section, title in result.meta.get("sections", {}).items():
            ws = by_title.get(title)
            if ws is None:
                continue
            header_row, label_col = _find_header_row(ws)
            if header_row is None:
                continue
            cy_col, py_col = _value_columns(ws, header_row, label_col)
            year_cols = _year_columns(ws, header_row)
            sheets.append(_scan_sheet(ws, section, captured, cy_col, py_col,
                                      header_row, year_cols))
    finally:
        wb.close()

    found = set(result.meta.get("sections", {}))
    missing = sorted({"BS", "PL", "CFS"} - found)
    return {"complete": all(not s.missed for s in sheets),
            "missing_sections": missing,
            "sheets": [{"sheet": s.sheet, "section": s.section,
                        "scanned_cols": s.scanned_cols, "missed": s.missed,
                        "ignored_year_cols": s.ignored_year_cols}
                       for s in sheets]}

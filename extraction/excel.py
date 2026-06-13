"""
Excel extraction — the reliable "fast path" (HANDOFF Phase 4).

Reads the primary statements (Balance Sheet, P&L, Cash Flow) from a real
financial-statement workbook into neutral LineItems, each figure carrying its
exact cell coordinate. Deterministic throughout (openpyxl); no LLM, no pandas
(pandas would discard the coordinates Guardrail 6 requires).

Header/column detection ports the heuristics in
legacy/xbrl_generator/parsers/smart_excel_parser.py: find the header row by
its "Particulars" cell, take current/previous-year columns from the
date-bearing headers (max 4-digit year = current year), and the note column
from a "Note" header.
"""

import re
from decimal import Decimal, InvalidOperation

import openpyxl
from openpyxl.utils import get_column_letter

from extraction.model import LineItem, SourceRef, ExtractionResult
from matcher.normalize import normalize_label

# sheet-name aliases -> section code. Matched case-insensitively, longest first.
_SECTION_ALIASES = {
    "BS": ["balance sheet", "balancesheet", "bs"],
    "PL": ["statement of profit", "profit and loss", "profit & loss", "p&l", "pl"],
    "CFS": ["cash flow statement", "cash flow", "cashflow", "cfs", "cf"],
}
_YEAR = re.compile(r"(?:19|20)\d{2}")
_HEADER_SCAN_ROWS = 15


def _section_for_sheet(title: str) -> str:
    n = normalize_label(title)
    best = None
    for section, aliases in _SECTION_ALIASES.items():
        for a in aliases:
            an = normalize_label(a)
            # exact match wins; else whole-token alias contained in the title
            if n == an or n in {normalize_label(x) for x in (a,)}:
                return section
            if an and (an == n or f" {an} " in f" {n} "):
                if best is None or len(an) > len(best[1]):
                    best = (section, an)
    return best[0] if best else None


def _to_decimal(v):
    """Parse a cell value to Decimal, or None. Booleans and non-numeric text
    are not figures. Handles commas, parentheses-negatives, and ₹/` symbols."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        if v != v:                      # NaN
            return None
        return Decimal(str(v))
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        clean = re.sub(r"[,\s₹`]", "", s)
        if clean.startswith("(") and clean.endswith(")"):
            clean = "-" + clean[1:-1]
        try:
            return Decimal(clean)
        except InvalidOperation:
            return None
    return None


def _find_header_row(ws):
    for r in range(1, min(_HEADER_SCAN_ROWS, ws.max_row) + 1):
        for c in range(1, ws.max_column + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == "particulars":
                return r, c
    return None, None


def _header_text(ws, header_row, col):
    """Concatenate a column's header text across the header row and the row
    below (filings often split 'As at' / '31 March 2025' over two rows)."""
    parts = []
    for rr in (header_row, header_row + 1):
        if rr > ws.max_row:
            break
        v = ws.cell(rr, col).value
        if isinstance(v, str):
            parts.append(v)
        elif hasattr(v, "year"):
            parts.append(str(v.year))
    return " ".join(parts)


def _year_columns(ws, header_row):
    out = []
    for c in range(1, ws.max_column + 1):
        years = _YEAR.findall(_header_text(ws, header_row, c))
        if years:
            out.append((c, max(int(y) for y in years)))
    return out


def _note_column(ws, header_row):
    for c in range(1, ws.max_column + 1):
        if "note" in normalize_label(_header_text(ws, header_row, c)):
            return c
    return None


def extract_sheet(ws, document: str, section: str) -> list:
    """Extract one statement worksheet into LineItems with coordinates."""
    header_row, label_col = _find_header_row(ws)
    if header_row is None:
        return []
    year_cols = _year_columns(ws, header_row)
    cy_col = py_col = None
    if year_cols:
        year_cols.sort(key=lambda x: x[1], reverse=True)
        cy_col = year_cols[0][0]
        if len(year_cols) > 1:
            py_col = year_cols[1][0]
    note_col = _note_column(ws, header_row)

    items = []
    for r in range(header_row + 1, ws.max_row + 1):
        label = ws.cell(r, label_col).value
        label = label.strip() if isinstance(label, str) else ""
        cy = _to_decimal(ws.cell(r, cy_col).value) if cy_col else None
        py = _to_decimal(ws.cell(r, py_col).value) if py_col else None
        note = ws.cell(r, note_col).value if note_col else None
        if not label and cy is None and py is None:
            continue                                  # blank spacer row
        items.append(LineItem(
            label=label, section=section, cy_value=cy, py_value=py,
            cy_source=SourceRef(document, ws.title,
                                f"{get_column_letter(cy_col)}{r}") if cy is not None else None,
            py_source=SourceRef(document, ws.title,
                                f"{get_column_letter(py_col)}{r}") if py is not None else None,
            note_ref=str(note).strip() if note not in (None, "") else None,
            row=r))
    return items


def extract_statements(xlsx_path: str) -> ExtractionResult:
    """Extract BS/PL/CFS from a financial-statement workbook."""
    import os
    document = os.path.basename(xlsx_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    line_items, sections_found = [], {}
    try:
        for ws in wb.worksheets:
            section = _section_for_sheet(ws.title)
            if section is None or section in sections_found:
                continue                               # one sheet per section
            items = extract_sheet(ws, document, section)
            if items:
                sections_found[section] = ws.title
                line_items.extend(items)
    finally:
        wb.close()
    return ExtractionResult(document=document, line_items=line_items,
                            meta={"sections": sections_found})

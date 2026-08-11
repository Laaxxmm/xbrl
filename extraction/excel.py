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

import openpyxl
from openpyxl.utils import get_column_letter

from extraction.model import LineItem, SourceRef, ExtractionResult, parse_decimal
from matcher.normalize import normalize_label

# sheet-name aliases -> section code. Matched case-insensitively, longest first.
_SECTION_ALIASES = {
    "BS": ["balance sheet", "balancesheet", "statement of financial position", "bs"],
    "PL": ["statement of profit and loss", "statement of profit", "profit and loss",
           "profit & loss", "income statement", "statement of income", "p&l", "pl"],
    "CFS": ["statement of cash flows", "cash flow statement", "cash flow",
            "cashflow", "cfs", "cf"],
}
_YEAR = re.compile(r"(?:19|20)\d{2}")
# header labels a CS may use for the line-item column
_HEADER_LABELS = {"particulars", "particular", "description", "descriptions",
                  "line item", "line items", "details", "head", "heads",
                  "head of account", "particulars of assets and liabilities"}
# words that mark a value column when no 4-digit year is present
_CY_WORDS = ("current year", "current period", "this year", "as at current")
_PY_WORDS = ("previous year", "prior year", "preceding year", "last year",
             "comparative")
_HEADER_SCAN_ROWS = 15
_MIN_NUMERIC_FOR_VALUE_COL = 3      # numeric cells needed to treat a col as values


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


def _find_header_row(ws):
    for r in range(1, min(_HEADER_SCAN_ROWS, ws.max_row) + 1):
        for c in range(1, ws.max_column + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) in _HEADER_LABELS:
                return r, c
    return None, None


def _value_columns(ws, header_row, label_col):
    """(cy_col, py_col). Prefer the date-bearing headers (max year = current
    year); otherwise fall back to 'current/previous year' wording, and finally
    to the first two numeric columns right of the label column (Indian FS list
    current year then previous year, left to right)."""
    year_cols = _year_columns(ws, header_row)
    if year_cols:
        year_cols.sort(key=lambda x: x[1], reverse=True)
        return year_cols[0][0], (year_cols[1][0] if len(year_cols) > 1 else None)

    cy = py = None
    for c in range(label_col + 1, ws.max_column + 1):
        text = normalize_label(_header_text(ws, header_row, c))
        if cy is None and any(w in text for w in _CY_WORDS):
            cy = c
        elif py is None and any(w in text for w in _PY_WORDS):
            py = c
    if cy is not None:
        return cy, py

    # last resort: first two columns with mostly-numeric data below the header
    numeric_cols = []
    for c in range(label_col + 1, ws.max_column + 1):
        n = sum(1 for r in range(header_row + 1,
                                 min(header_row + 30, ws.max_row) + 1)
                if parse_decimal(ws.cell(r, c).value) is not None)
        if n >= _MIN_NUMERIC_FOR_VALUE_COL:
            numeric_cols.append(c)
    if numeric_cols:
        return numeric_cols[0], (numeric_cols[1] if len(numeric_cols) > 1 else None)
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
    cy_col, py_col = _value_columns(ws, header_row, label_col)
    note_col = _note_column(ws, header_row)

    # label may sit right of the "Particulars" header column (indented layouts
    # put section heads in one column and line items 1-2 columns further in),
    # so fall back to the rightmost text cell left of the value columns
    first_val_col = min(c for c in (cy_col, py_col) if c) if (cy_col or py_col) \
        else ws.max_column + 1

    def _row_label(r):
        v = ws.cell(r, label_col).value
        if isinstance(v, str) and v.strip():
            return v.strip()
        for c in range(first_val_col - 1, 0, -1):
            if c == label_col:
                continue
            v = ws.cell(r, c).value
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""

    items = []
    for r in range(header_row + 1, ws.max_row + 1):
        label = _row_label(r)
        cy = parse_decimal(ws.cell(r, cy_col).value) if cy_col else None
        py = parse_decimal(ws.cell(r, py_col).value) if py_col else None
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


def extract_statements(xlsx_path: str, overrides=None) -> ExtractionResult:
    """Extract BS/PL/CFS from a financial-statement workbook.

    overrides = {"BS": {"sheet": <title|None>, "scale": 1|1000|100000}, ...} —
    the sheet the CS picked for that section (None = section not in this
    workbook, skip it) and the presentation scale its figures are in. Every
    extracted CY/PY figure of that section is multiplied to absolute rupees;
    source cells are untouched. Without overrides: today's behaviour — first
    alias-matching sheet per section, scale 1 (never multiply unasked)."""
    import os
    overrides = overrides or {}
    document = os.path.basename(xlsx_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    line_items, sections_found = [], {}
    try:
        for ws in wb.worksheets:
            section = _section_for_sheet(ws.title)
            if section is None:
                continue
            pick = overrides.get(section)
            if pick is not None:
                if ws.title != pick.get("sheet"):
                    continue                           # CS picked another / none
            elif section in sections_found:
                continue                               # one sheet per section
            items = extract_sheet(ws, document, section)
            if items:
                scale = int((pick or {}).get("scale") or 1)
                if scale != 1:
                    for li in items:
                        if li.cy_value is not None:
                            li.cy_value *= scale
                        if li.py_value is not None:
                            li.py_value *= scale
                sections_found[section] = ws.title
                line_items.extend(items)
    finally:
        wb.close()
    return ExtractionResult(document=document, line_items=line_items,
                            meta={"sections": sections_found})


# Declared presentation scale -> factor to absolute rupees. XBRL must be filed
# in absolute rupees; a workbook kept in '000 / lakhs / crores would be read
# 1000x / 100000x / 10^7 x wrong. We DETECT the declared scale and surface it
# for the CS to confirm (the golden's headers say "'000" yet its figures are in
# absolute rupees, so the declaration is a prompt-to-verify, never auto-applied).
_SCALE_PHRASES = [
    ("in crores", 10000000), ("in crore", 10000000),
    ("in lakhs", 100000), ("in lacs", 100000), ("in lakh", 100000),
    ("in millions", 1000000), ("in million", 1000000),
    ("in thousands", 1000), ("in thousand", 1000),
    ("in '000", 1000), ("in 000", 1000), ("in `000", 1000),
    ("in hundreds", 100),
]


def sheet_scale_hint(ws):
    """Declared presentation scale in one sheet's top rows, or None."""
    for r in range(1, 13):
        for c in range(1, 11):
            v = ws.cell(r, c).value
            if not isinstance(v, str):
                continue
            low = v.lower()
            for phrase, factor in _SCALE_PHRASES:
                if phrase in low:
                    return {"phrase": v.strip(), "factor": factor}
    return None


def detect_scale_hint(xlsx_path: str):
    """Scan statement headers for a declared presentation scale. Returns
    {"phrase": <as written>, "factor": <int>} when the figures are declared in
    anything other than absolute rupees, else None. A hint only — never applied
    automatically (see note above)."""
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    try:
        for ws in wb.worksheets:
            if _section_for_sheet(ws.title) is None:
                continue
            hint = sheet_scale_hint(ws)
            if hint:
                return hint
    finally:
        wb.close()
    return None


def section_sheet_candidates(xlsx_path: str) -> dict:
    """Every sheet that could BE each statement, for the CS to choose from.

    Same title detection as extraction, but it keeps ALL matches instead of the
    first: real workbooks carry the same statement twice at different scales
    ("Balance Sheet In Lakh" and "Balance Sheet"). Note-schedule sheets match
    the same aliases ("Note PL") but are never a primary statement — they are
    read by extraction/notes.py — so they are excluded here.

    {"BS": [{"sheet", "factor", "phrase", "years"}, ...], "PL": [...], "CFS": [...]}
    factor/phrase are the sheet's own declared scale (None when undeclared);
    years are the 4-digit years in its column headers, newest first."""
    out = {"BS": [], "PL": [], "CFS": []}
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    try:
        for ws in wb.worksheets:
            section = _section_for_sheet(ws.title)
            if section is None or {"note", "notes"} & set(
                    normalize_label(ws.title).split()):
                continue
            hint = sheet_scale_hint(ws) or {}
            header_row, _ = _find_header_row(ws)
            years = sorted({y for _, y in _year_columns(ws, header_row)},
                           reverse=True) if header_row else []
            out[section].append({"sheet": ws.title, "factor": hint.get("factor"),
                                 "phrase": hint.get("phrase"), "years": years})
    finally:
        wb.close()
    return out

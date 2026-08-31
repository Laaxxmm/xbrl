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

Phase B hardening:
  B1: Multi-strategy header detection (Hindi, Tally, Schedule, column-content)
  B2: Merged-cell header handling
  B3: Multi-column value detection (amount indicators, date headers, 3+ cols)
  B4: Subtotal/header-line filtering with is_structural on LineItem
  B5: Note-sheet boundary detection (tag with section="NOTE")
  B6: Extraction confidence scoring per LineItem
  B8: Tally export format support
  B9: Row-level extraction report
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
# Indian date format dd.mm.yyyy -> year extraction
_INDIAN_DATE = re.compile(r"(\d{2})[./](\d{2})[./](\d{4})")

# header labels a CS may use for the line-item column (B1: expanded)
_HEADER_LABELS = {
    # English
    "particulars", "particular", "description", "descriptions",
    "line item", "line items", "details", "head", "heads",
    "head of account", "particulars of assets and liabilities",
    # B1: additional labels
    "schedule", "notes", "line item",
    # Hindi
    "विवरण", "विवरण एवं राशि", "खाता",
}
# words that mark a value column when no 4-digit year is present
_CY_WORDS = ("current year", "current period", "this year", "as at current")
_PY_WORDS = ("previous year", "prior year", "preceding year", "last year",
             "comparative")
# B3: amount column indicators
_AMOUNT_HEADERS = re.compile(
    r"(?:amount\s*(?:\(\s*₹?\s*\))?|rs\.?|₹|inr|in rupees)", re.I)

_HEADER_SCAN_ROWS = 15
_MIN_NUMERIC_FOR_VALUE_COL = 3      # numeric cells needed to treat a col as values

# B5: note-sheet name patterns
_NOTE_SHEET_PATTERNS = [
    "note", "notes", "schedule", "schedules", "annexure", "annexures",
    "disclosure", "disclosures", "additional information",
    "notes to accounts", "notes to financial", "explanatory notes",
]

# Hindi labels that survive normalize_label (which strips non-Latin chars).
# Checked against raw cell text, not normalized.
_HINDI_LABELS = {"विवरण", "विवरण एवं राशि", "खाता"}

# B4: structural label patterns
_STRUCTURAL_PATTERNS = [
    # Enumeration prefixes: A., B., (A), (B), I., II., 1., 2., (i), (ii)
    re.compile(r"^[a-z]\.\s", re.I),
    re.compile(r"^\(?[a-z]\)\s*", re.I),
    re.compile(r"^[ivx]+\.\s", re.I),
    re.compile(r"^\(?[ivx]+\)\s*", re.I),
    re.compile(r"^\d+\.\s", re.I),
    # Totals
    re.compile(r"^total\b", re.I),
    re.compile(r"^grand total\b", re.I),
    re.compile(r"^sub[- ]?total\b", re.I),
    # Indian FS section headers
    re.compile(r"^equity( and liabilities)?\b", re.I),
    re.compile(r"^shareholders\b", re.I),
    re.compile(r"^current assets\b", re.I),
    re.compile(r"^non[- ]current assets\b", re.I),
    re.compile(r"^current liabilities\b", re.I),
    re.compile(r"^non[- ]current liabilities\b", re.I),
    re.compile(r"^revenue from operations\b", re.I),
    re.compile(r"^other income\b", re.I),
    re.compile(r"^finance costs?\b", re.I),
    re.compile(r"^total (revenue|income|expenses?)\b", re.I),
    re.compile(r"^profit (before|after)\b", re.I),
    re.compile(r"^cash flows? (from|used in)\b", re.I),
    re.compile(r"^net (profit|loss|cash)\b", re.I),
    re.compile(r"^total assets\b", re.I),
    re.compile(r"^total liabilities\b", re.I),
    re.compile(r"^(?:equity and liabilities|assets)$", re.I),
    re.compile(r"^income\b", re.I),
    re.compile(r"^expenses?\b", re.I),
]

# B8: Tally detection markers
_TALLY_MARKERS = re.compile(r"tally|audit report|statutory|compliance|gst", re.I)

# B6: formula error patterns
_FORMULA_ERRORS = re.compile(r"^#[A-Z/!]+\b")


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


# ── B2: Merged-cell handling ─────────────────────────────────────────────

def _merged_text(ws, row, col):
    """Read a cell's text, resolving merged cells. If (row, col) is part of
    a merged range, reads the top-left cell. Concatenates non-empty values
    from all cells in the merge range for multi-line merged headers.
    Returns the text string or empty string."""
    if hasattr(ws, 'merged_cells') and ws.merged_cells.ranges:
        for mr in ws.merged_cells.ranges:
            if (row, col) in mr:
                # Read the anchor (top-left) cell
                anchor_val = ws.cell(mr.min_row, mr.min_col).value
                parts = []
                if anchor_val is not None:
                    parts.append(str(anchor_val).strip())
                # Also scan other cells in the merge for multi-line headers
                for rr in range(mr.min_row, mr.max_row + 1):
                    for cc in range(mr.min_col, mr.max_col + 1):
                        if rr == mr.min_row and cc == mr.min_col:
                            continue
                        v = ws.cell(rr, cc).value
                        if v is not None and str(v).strip():
                            parts.append(str(v).strip())
                return " ".join(parts)
    v = ws.cell(row, col).value
    return str(v).strip() if isinstance(v, str) else ""


def _header_text(ws, header_row, col):
    """Concatenate a column's header text across rows above and below the
    header row (filings often split 'As at' / '31 March 2025' over two rows).
    Uses _merged_text to handle merged header cells (B2).
    Looks at: header_row-2, header_row-1, header_row, header_row+1."""
    parts = []
    for rr in range(max(1, header_row - 2), min(header_row + 2, ws.max_row + 1)):
        text = _merged_text(ws, rr, col)
        if text:
            parts.append(text)
        else:
            v = ws.cell(rr, col).value
            if hasattr(v, "year"):
                parts.append(str(v.year))
    return " ".join(parts)


# ── B1: Multi-strategy header detection ─────────────────────────────────

def _find_header_row(ws):
    """Find the header row and label column using multiple strategies (B1).

    Strategy 1: Known header labels in first 15 rows (expanded set incl. Hindi,
    Schedule, Notes, Description, Line Item, Details, Particulars of A&L).
    Strategy 2: First column where >60% of next 30 rows contain text.
    Strategy 3: Tally-style — "Particulars" in column B (index 2).
    Strategy 4: Scan merged cells in header area.

    Returns (header_row, label_col) or (None, None)."""
    # Strategy 1: Known header labels, expanded set, first 15 rows
    for r in range(1, min(_HEADER_SCAN_ROWS, ws.max_row) + 1):
        for c in range(1, min(ws.max_column + 1, 10)):  # scan up to col J
            text = _merged_text(ws, r, c)
            # B1: Check raw text for Hindi labels (normalize strips them)
            raw_stripped = text.strip().lower() if text else ""
            if raw_stripped in _HINDI_LABELS:
                return r, c
            norm = normalize_label(text)
            if norm in _HEADER_LABELS:
                return r, c

    # Strategy 4: Scan for merged cells spanning the header area
    if hasattr(ws, 'merged_cells') and ws.merged_cells.ranges:
        for mr in ws.merged_cells.ranges:
            if mr.min_row > _HEADER_SCAN_ROWS:
                continue
            for rr in range(mr.min_row, min(mr.max_row + 1, _HEADER_SCAN_ROWS + 1)):
                for cc in range(mr.min_col, min(mr.max_col + 1, 10)):
                    text = _merged_text(ws, rr, cc)
                    raw_stripped = text.strip().lower() if text else ""
                    if raw_stripped in _HINDI_LABELS:
                        return mr.min_row, mr.min_col
                    norm = normalize_label(text)
                    if norm in _HEADER_LABELS:
                        return mr.min_row, mr.min_col

    # Strategy 2: Find the first column where >60% of the next 30 rows
    # contain text (not numbers, not blank) — that's probably the label column
    best_col, best_ratio = None, 0.0
    for c in range(1, min(10, ws.max_column + 1)):
        text_count = 0
        total = 0
        start_r = 1
        for r in range(start_r, min(start_r + 30, ws.max_row) + 1):
            v = ws.cell(r, c).value
            if v is None:
                continue
            total += 1
            if isinstance(v, str) and v.strip():
                text_count += 1
        if total >= 5:
            ratio = text_count / total
            if ratio > best_ratio:
                best_ratio = ratio
                best_col = c

    if best_col and best_ratio >= 0.60:
        # The header row is the first row with text in that column
        for r in range(1, min(6, ws.max_row) + 1):
            if _merged_text(ws, r, best_col):
                return r, best_col
        return 1, best_col

    # Strategy 3: Tally-style — "Particulars" might be in column B (index 2)
    for r in range(1, min(6, ws.max_row) + 1):
        for c in range(2, 4):  # columns B, C
            text = _merged_text(ws, r, c)
            norm = normalize_label(text)
            if norm in ("particulars", "particular"):
                return r, c

    return None, None


# ── B3: Multi-column value detection ────────────────────────────────────

def _is_numeric_column(ws, col, start_row, n=30):
    """Count how many of the next n rows in col (from start_row+1) contain
    numeric values. Returns the count."""
    count = 0
    for r in range(start_row + 1, min(start_row + n + 1, ws.max_row) + 1):
        if parse_decimal(ws.cell(r, col).value) is not None:
            count += 1
    return count


def _year_columns(ws, header_row):
    """Find columns with 4-digit years in their headers.
    B3: also detect years from Indian date format (dd.mm.yyyy)."""
    out = []
    for c in range(1, ws.max_column + 1):
        text = _header_text(ws, header_row, c)
        years = _YEAR.findall(text)
        # B3: also check Indian date format for year
        if not years:
            for m in _INDIAN_DATE.finditer(text):
                years.append(m.group(3))
        if years:
            out.append((c, max(int(y) for y in years)))
    return out


def _value_columns(ws, header_row, label_col):
    """(cy_col, py_col). Multi-strategy value column detection (B3).

    Priority 1: Date-bearing headers (max year = current year).
      B3: also handles dd.mm.yyyy date formats.
    Priority 2: 'Current/previous year' wording.
    Priority 3: Amount column headers ("Amount (₹)", "Rs.", etc.).
    Priority 4: All numeric-heavy columns paired by count (3+ column layouts).
    Priority 5: First two numeric columns right of label."""
    # Priority 1: Year-bearing headers
    year_cols = _year_columns(ws, header_row)
    if year_cols:
        year_cols.sort(key=lambda x: x[1], reverse=True)
        # B3: 3+ column layouts — pair all year-bearing columns by year (largest=CY, next=PY)
        cy = year_cols[0][0]
        py = year_cols[1][0] if len(year_cols) > 1 else None
        return cy, py

    # Priority 2: CY/PY wording
    cy = py = None
    for c in range(label_col + 1, ws.max_column + 1):
        text = normalize_label(_header_text(ws, header_row, c))
        if cy is None and any(w in text for w in _CY_WORDS):
            cy = c
        elif py is None and any(w in text for w in _PY_WORDS):
            py = c
    if cy is not None:
        return cy, py

    # Priority 3: Amount indicators (B3)
    amount_cols = []
    for c in range(label_col + 1, ws.max_column + 1):
        text = _header_text(ws, header_row, c)
        if _AMOUNT_HEADERS.search(text):
            amount_cols.append(c)
    if len(amount_cols) >= 2:
        return amount_cols[0], amount_cols[1]
    elif len(amount_cols) == 1 and amount_cols[0] + 1 <= ws.max_column:
        return amount_cols[0], amount_cols[0] + 1

    # Priority 4: Numeric-heavy columns paired by count (B3: 3+ column)
    numeric_cols = []
    for c in range(label_col + 1, ws.max_column + 1):
        n = _is_numeric_column(ws, c, header_row)
        if n >= _MIN_NUMERIC_FOR_VALUE_COL:
            numeric_cols.append((c, n))
    if len(numeric_cols) >= 3:
        # B3: For 3+ columns, pick the two with the most numeric data
        numeric_cols.sort(key=lambda x: x[1], reverse=True)
        return numeric_cols[0][0], numeric_cols[1][0]
    elif len(numeric_cols) >= 2:
        return numeric_cols[0][0], numeric_cols[1][0]
    elif len(numeric_cols) == 1:
        return numeric_cols[0][0], None

    # Priority 5: Tally fallback (B8)
    if label_col <= 3:
        tally_cols = []
        for c in range(5, min(9, ws.max_column + 1)):
            n = _is_numeric_column(ws, c, header_row)
            if n >= 2:
                tally_cols.append((c, n))
        if len(tally_cols) >= 2:
            return tally_cols[0][0], tally_cols[1][0]
        elif len(tally_cols) == 1:
            return tally_cols[0][0], None

    return None, None


def _note_column(ws, header_row):
    for c in range(1, ws.max_column + 1):
        if "note" in normalize_label(_header_text(ws, header_row, c)):
            return c
    return None


# ── B4: Structural label detection ─────────────────────────────────────

def _is_structural_label(label: str) -> bool:
    """Check if a label is a structural header/subtotal, not a data line (B4).

    Matches:
    - Enumeration prefixes: A., B., (A), (B), I., II., 1., 2., (i), (ii)
    - Total/subtotal variants
    - Known Indian FS section headers: Current Assets, Non-Current Assets, etc.
    """
    if not label or not label.strip():
        return False
    norm = normalize_label(label)
    if not norm:
        return False
    # Purely numeric (like "1") is not structural by itself
    if re.match(r"^\d+(\.\d+)?$", norm):
        return False
    for pat in _STRUCTURAL_PATTERNS:
        if pat.match(label):
            return True
    return False


# ── B6: Extraction confidence scoring ────────────────────────────────────

def _score_extraction_confidence(ws, row, label_col, cy_col, py_col,
                                  label, cy, py) -> str:
    """Score extraction confidence for a single row (B6).

    Returns "high", "medium", or "low".

    - high: label is non-empty text, cy/py are proper Decimals, cell format is numeric
    - medium: label found but value cell format is text, or label is very short (<3 chars)
    - low: no label, or value looks like a formula error (#N/A, #REF, #DIV/0),
      or value is zero for a line that typically isn't
    """
    issues = []

    # Check label quality
    has_label = bool(label and label.strip())
    short_label = has_label and len(label.strip()) < 3

    # Check for formula errors in value cells
    for val_col, val in [(cy_col, cy), (py_col, py)]:
        if val_col is None:
            continue
        raw = ws.cell(row, val_col).value
        if isinstance(raw, str) and _FORMULA_ERRORS.match(raw):
            return "low"

    # No label at all
    if not has_label:
        if cy is not None or py is not None:
            return "medium"  # has value but no label (subtotal)
        return "low"

    # Short label
    if short_label:
        issues.append("short_label")

    # Check if value cells contain text that was parsed (might be formula-as-string)
    for val_col, val in [(cy_col, cy), (py_col, py)]:
        if val_col is None or val is None:
            continue
        raw = ws.cell(row, val_col).value
        if isinstance(raw, str):
            issues.append("text_in_value_cell")

    # Zero value check (not inherently low, but flag it)
    if (cy is not None and cy == 0) and (py is not None and py == 0):
        issues.append("both_zero")

    if issues:
        if any(i in ("text_in_value_cell", "both_zero") for i in issues):
            return "medium"
        return "medium"

    # Both values present and label is good -> high
    if cy is not None or py is not None:
        return "high"

    # Label-only row (no values) is medium
    return "medium"


# ── B5: Note-sheet boundary detection ──────────────────────────────────

def _is_note_sheet(ws) -> bool:
    """Determine if a worksheet is a note/disclosure schedule (B5).

    Returns True if the sheet name contains: note, schedule, annexure.
    OR: the sheet has no recognized header but has numeric data in columns.
    """
    title = ws.title
    norm = normalize_label(title)

    # If it's a recognized primary statement, it's not a note sheet
    if _section_for_sheet(title) is not None:
        return False

    # Check name patterns
    for pattern in _NOTE_SHEET_PATTERNS:
        if pattern in norm:
            return True
    if re.match(r"^(note|schedule|annexure)\s+\d", norm):
        return True

    # Heuristic: no header labels found but has numeric data
    header_row, _ = _find_header_row(ws)
    if header_row is None and ws.max_row > 3:
        num_count = 0
        for r in range(1, min(15, ws.max_row) + 1):
            for c in range(1, min(8, ws.max_column + 1)):
                v = ws.cell(r, c).value
                if parse_decimal(v) is not None:
                    num_count += 1
        if num_count >= 5:
            return True

    return False


# ── B8: Tally export format detection ───────────────────────────────────

def _detect_tally_format(ws) -> bool:
    """Heuristic detection of Tally-exported Excel files (B8).

    Tally exports have: 'Particulars' in column A, amounts in columns F/G/H.
    Tally sheet names often end with dates or have specific patterns.
    """
    # Check for Tally markers in the first few rows
    for r in range(1, min(6, ws.max_row) + 1):
        for c in range(1, min(12, ws.max_column + 1)):
            v = ws.cell(r, c).value
            if isinstance(v, str) and _TALLY_MARKERS.search(v):
                return True

    # Check for Tally-style layout: 'Particulars' in cols A-B, amounts in F-H
    for r in range(1, min(5, ws.max_row) + 1):
        for c in range(1, 3):
            text = _merged_text(ws, r, c)
            if normalize_label(text) in ("particulars", "particular"):
                # Check for numeric data in F-H columns
                for vc in range(6, min(9, ws.max_column + 1)):
                    if ws.max_row > r and parse_decimal(ws.cell(r + 1, vc).value) is not None:
                        return True
                # Also check if there are many columns (Tally tends to be wide)
                if ws.max_column >= 6:
                    return True
    return False


# ── Core extraction ─────────────────────────────────────────────────────

def extract_sheet(ws, document: str, section: str) -> list:
    """Extract one statement worksheet into LineItems with coordinates.
    Enhanced with B2 (merged cells), B4 (structural labels), B6 (confidence)."""
    header_row, label_col = _find_header_row(ws)
    if header_row is None:
        return []
    cy_col, py_col = _value_columns(ws, header_row, label_col)
    note_col = _note_column(ws, header_row)

    items = []
    for r in range(header_row + 1, ws.max_row + 1):
        # B2: Use _merged_text for label reading
        label = _merged_text(ws, r, label_col)
        label = label.strip() if label else ""
        cy = parse_decimal(ws.cell(r, cy_col).value) if cy_col else None
        py = parse_decimal(ws.cell(r, py_col).value) if py_col else None
        note = ws.cell(r, note_col).value if note_col else None
        if not label and cy is None and py is None:
            continue                                  # blank spacer row

        # B4: Check if this is a structural row
        structural = _is_structural_label(label)

        # B6: Score confidence
        confidence = _score_extraction_confidence(
            ws, r, label_col, cy_col, py_col, label, cy, py)

        items.append(LineItem(
            label=label, section=section, cy_value=cy, py_value=py,
            cy_source=SourceRef(document, ws.title,
                                f"{get_column_letter(cy_col)}{r}") if cy is not None else None,
            py_source=SourceRef(document, ws.title,
                                f"{get_column_letter(py_col)}{r}") if py is not None else None,
            note_ref=str(note).strip() if note not in (None, "") else None,
            row=r,
            is_structural=structural,
            confidence=confidence))
    return items


def extract_statements(xlsx_path: str) -> ExtractionResult:
    """Extract BS/PL/CFS from a financial-statement workbook.
    B5: Note sheets are also extracted and tagged with section="NOTE".
    D7: Detects CFS method (indirect vs direct) and sets
    meta['cfs_method']."""
    import os
    document = os.path.basename(xlsx_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    line_items, sections_found = [], {}
    meta = {"sections": {}}
    try:
        for ws in wb.worksheets:
            section = _section_for_sheet(ws.title)
            if section is None:
                # B5: Check if this is a note sheet
                if _is_note_sheet(ws):
                    section = "NOTE"
                else:
                    continue
            if section in sections_found:
                continue
            items = extract_sheet(ws, document, section)
            if items:
                sections_found[section] = ws.title
                line_items.extend(items)
    finally:
        wb.close()
    # D7: CFS method detection
    meta["sections"] = sections_found
    if "CFS" in sections_found:
        meta["cfs_method"] = _detect_cfs_method(line_items)
    return ExtractionResult(document=document, line_items=line_items,
                            meta=meta)


def _detect_cfs_method(line_items: list) -> str:
    """Detect whether the CFS uses the indirect or direct method.

    Indirect method: starts with 'Net Profit' / 'Profit before tax'.
    Direct method: starts with 'Cash received from customers' /
    'Cash generated from operations'.
    Returns 'indirect', 'direct', or 'unknown'."""
    cfs_items = [li for li in line_items if li.section == "CFS"]
    if not cfs_items:
        return "unknown"
    # Check first few valued items for method indicators
    for li in cfs_items[:15]:
        norm = normalize_label(li.label)
        if not norm:
            continue
        if "net profit" in norm or "net loss" in norm:
            return "indirect"
        if "cash received from customer" in norm or "cash generated from" in norm:
            return "direct"
        if "cash flow from operating" in norm and li.cy_value is not None:
            # The label itself is generic; check if the NEXT valued line
            # is net-profit (indirect) vs. cash-from-customers (direct)
            pass
    # Fallback: check if 'Net Profit' appears anywhere in CFS items
    for li in cfs_items:
        norm = normalize_label(li.label)
        if "net profit" in norm and li.cy_value is not None:
            return "indirect"
    return "unknown"


# ── B9: Row-level extraction report ─────────────────────────────────────

def extraction_report(xlsx_path: str) -> dict:
    """Produce a row-level extraction report (B9).

    Returns:
    {
        "sheets_found": ["BS", "PL", ...],
        "items_per_section": {"BS": N, "PL": N, ...},
        "confidence_distribution": {"high": N, "medium": N, "low": N},
        "issues": [...],
    }
    """
    import os
    document = os.path.basename(xlsx_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    sheets_found = []
    items_per_section = {}
    confidence_distribution = {"high": 0, "medium": 0, "low": 0}
    issues = []

    try:
        for ws in wb.worksheets:
            section = _section_for_sheet(ws.title)
            if section is None:
                if _is_note_sheet(ws):
                    section = "NOTE"
                else:
                    issues.append(f"Sheet '{ws.title}' could not be parsed (no header detected)")
                    continue

            items = extract_sheet(ws, document, section)
            if not items:
                issues.append(f"Sheet '{ws.title}' ({section}) yielded no line items")
                continue

            sheets_found.append(section)
            items_per_section[section] = len(items)

            for li in items:
                confidence_distribution[li.confidence] = \
                    confidence_distribution.get(li.confidence, 0) + 1
                # Flag low-confidence rows
                if li.confidence == "low":
                    issues.append(
                        f"Low confidence: {ws.title} row {li.row} "
                        f"label='{li.label[:40]}'")
                # Flag rows where both values are None (might be missed)
                if li.cy_value is None and li.py_value is None:
                    if li.label.strip():  # has label but no values
                        issues.append(
                            f"No values: {ws.title} row {li.row} "
                            f"label='{li.label[:40]}'")
    finally:
        wb.close()

    return {
        "sheets_found": sheets_found,
        "items_per_section": items_per_section,
        "confidence_distribution": confidence_distribution,
        "issues": issues,
    }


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
            for r in range(1, 13):
                for c in range(1, 11):
                    v = ws.cell(r, c).value
                    if not isinstance(v, str):
                        continue
                    low = v.lower()
                    for phrase, factor in _SCALE_PHRASES:
                        if phrase in low:
                            return {"phrase": v.strip(), "factor": factor}
    finally:
        wb.close()
    return None

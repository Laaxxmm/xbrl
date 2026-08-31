"""Excel extraction v2 — hardened for production (Phase B).Extends the v1 extractor with:
  B1: Multi-strategy header detection (Hindi, Tally, Schedule headers,
      column-content heuristics)
  B2: Merged-cell header handling
  B3: Multi-column value detection
  B4: Subtotal/header-line filtering
  B5: Note-sheet boundary detection
  B6: Extraction confidence scoring per cell
  B8: Tally export format support
  B9: Row-level extraction report (JSON)

All extraction remains deterministic (openpyxl). No LLM in the numeric path.
Guardrail 6 preserved: every figure carries its source cell coordinate.

The public API is backwards-compatible: extract_statements() and
detect_scale_hint() work as before. New: extract_with_report() returns
the LineItems plus a per-row extraction report for the preview screen (B7).
"""
import re
import json
import os
import logging
from dataclasses import dataclass, field, asdict
from decimal import Decimal
from typing import List, Optional, Tuple, Dict, Any

import openpyxl
from openpyxl.utils import get_column_letter

from extraction.model import (
    LineItem, SourceRef, ExtractionResult, parse_decimal)
from matcher.normalize import normalize_label

logger = logging.getLogger(__name__)

# ── Sheet-name aliases -> section code (case-insensitive, longest first) ──
_SECTION_ALIASES: Dict[str, List[str]] = {
    "BS": ["balance sheet", "balancesheet", "statement of financial position",
            "bs", "form a", "form a - balance sheet"],
    "PL": ["statement of profit and loss", "statement of profit", "profit and loss",
           "profit & loss", "income statement", "statement of income", "p&l", "pl",
           "form b", "statement of comprehensive income"],
    "CFS": ["statement of cash flows", "cash flow statement", "cash flow",
            "cashflow", "cfs", "cf", "form c", "cash flow statement (indirect)",
            "cash flow statement (direct)"],
}

# Note-sheet name patterns (these are NOT primary statements)
_NOTE_SHEET_PATTERNS = [
    "note", "notes", "schedule", "schedules", "annexure", "annexures",
    "disclosure", "disclosures", "additional information",
    "notes to accounts", "notes to financial", "explanatory notes",
]

# Header label patterns (expanded from v1)
_HEADER_LABELS = {
    # English
    "particulars", "particular", "description", "descriptions",
    "line item", "line items", "details", "head", "heads",
    "head of account", "particulars of assets and liabilities",
    # Hindi
    "विवरण", "विवरण एवं राशि", "खाता",
    # Tally-specific
    "particulars ",
}

# Words that mark a value column when no 4-digit year is present
_CY_WORDS = (
    "current year", "current period", "this year", "as at current", "current",
)
_PY_WORDS = (
    "previous year", "prior year", "preceding year", "last year",
    "comparative", "previous", "prior",
)

# Amount column indicators
_AMOUNT_INDICATORS = re.compile(
    r"(?:rs\.?|₹|inr|amount|" + chr(8377) + r"|in rupees)", re.I)

# Structural/subtotal row patterns (B4)
_STRUCTURAL_LABELS = re.compile(
    r"^(?:"
    r"total|sub-total|subtotal|grand total"
    r"|\(?a\)?|\(?b\)?|\(?c\)?|\(?i\)?|\(?ii\)?|\(?iii\)?"
    r"|equity and liabilities|assets|current assets|non-current assets"
    r"|current liabilities|non-current liabilities"
    r"|income|expenses|profit|loss"
    r"|cash flows from|cash flows? used in"
    r"|^[a-z]\.\s"
    r")", re.I)

_HEADER_SCAN_ROWS = 20
_MAX_HEADER_COL = 8
_MIN_NUMERIC_FOR_VALUE_COL = 3
_YEAR = re.compile(r"(?:19|20)\d{2}")

# Tally detection markers
_TALLY_MARKERS = re.compile(r"tally|audit report|statutory|compliance|gst", re.I)


# ── Confidence scoring (B6) ──────────────────────────────────────────────

@dataclass(frozen=True)
class ExtractionConfidence:
    """Per-cell extraction confidence for the preview screen."""
    cy_confidence: float
    py_confidence: float
    issues: List[str] = field(default_factory=list)

    @property
    def level(self) -> str:
        avg = (self.cy_confidence + self.py_confidence) / 2
        if avg >= 0.85:
            return "green"
        if avg >= 0.6:
            return "amber"
        return "red"


def _cell_confidence(ws, row, col, is_value_col):
    """Score how confident we are that this cell was read correctly."""
    if col is None:
        return 0.0, ["no value column detected"]
    cell = ws.cell(row, col)
    issues = []
    confidence = 0.9

    if cell.value is None:
        return 0.0, ["empty cell"]

    parsed = parse_decimal(cell.value)
    if parsed is None:
        if isinstance(cell.value, str) and cell.value.strip():
            confidence -= 0.5
            issues.append("text in value column (not a number)")
        else:
            return 0.0, ["no parseable number"]

    if isinstance(cell.value, str):
        clean = re.sub(r"[,\u20b9`\s\(\)]", "", cell.value)
        if clean and not re.match(r"^-?[\d.]+$", clean):
            confidence -= 0.3
            issues.append("mixed text+number (may have been misread)")

    return max(0.0, min(1.0, confidence)), issues


def _sheet_level_issues(ws, header_row, cy_col, py_col, data_rows):
    """Detect sheet-level extraction issues."""
    issues = []
    if cy_col:
        numeric_count = sum(
            1 for r in data_rows
            if parse_decimal(ws.cell(r, cy_col).value) is not None)
        if numeric_count < 3:
            issues.append(
                f"only {numeric_count} numeric values in CY column (may be wrong column)")
    if cy_col and data_rows:
        vals = [parse_decimal(ws.cell(r, cy_col).value) for r in data_rows]
        vals = [v for v in vals if v is not None]
        if vals and all(v == 0 for v in vals):
            issues.append("all extracted values are zero (possible column misalignment)")
    return issues


# ── Merged-cell handling (B2) ────────────────────────────────────────────

def _read_merged_text(ws, row, col):
    """Read cell value, resolving merged cells."""
    if hasattr(ws, 'merged_cells') and ws.merged_cells.ranges:
        for merged_range in ws.merged_cells.ranges:
            if (row, col) in merged_range:
                v = ws.cell(merged_range.min_row, merged_range.min_col).value
                return str(v).strip() if isinstance(v, str) else ""
    v = ws.cell(row, col).value
    return str(v).strip() if isinstance(v, str) else ""


# ── Multi-strategy header detection (B1) ────────────────────────────────

def _find_header_row_v2(ws):
    """Multi-strategy header detection.
    Strategy 1: Known header labels in first 20 rows
    Strategy 2: First column where >55% of cells below are text
    Strategy 3: Tally-style layout detection
    Returns (header_row, label_col) or (None, None).
    """
    # Strategy 1: Exact header label match (expanded set)
    for r in range(1, min(_HEADER_SCAN_ROWS, ws.max_row) + 1):
        for c in range(1, min(_MAX_HEADER_COL, ws.max_column) + 1):
            text = _read_merged_text(ws, r, c)
            norm = normalize_label(text)
            if norm in _HEADER_LABELS:
                return r, c

    # Strategy 2: Find column with most text content below row 1
    best_col, best_text_ratio = None, 0.0
    for c in range(1, min(8, ws.max_column) + 1):
        text_count = 0
        total = 0
        for r in range(2, min(35, ws.max_row) + 1):
            v = ws.cell(r, c).value
            if v is None:
                continue
            total += 1
            if isinstance(v, str) and v.strip():
                text_count += 1
        if total >= 5:
            ratio = text_count / total
            if ratio > best_text_ratio:
                best_text_ratio = ratio
                best_col = c

    if best_col and best_text_ratio >= 0.55:
        for r in range(1, 6):
            v = _read_merged_text(ws, r, best_col)
            if v:
                return r, best_col
        return 1, best_col

    # Strategy 3: Tally — 'Particulars' in first 2 cols
    for r in range(1, min(6, ws.max_row) + 1):
        for c in range(1, 3):
            v = _read_merged_text(ws, r, c)
            if normalize_label(v) in ("particulars", "particular"):
                return r, c

    return None, None


# ── Multi-column value detection (B3) ────────────────────────────────────

def _header_text_v2(ws, header_row, col):
    """Concatenate header text across up to 3 rows."""
    parts = []
    for rr in range(header_row, min(header_row + 3, ws.max_row + 1)):
        v = _read_merged_text(ws, rr, col)
        if v:
            parts.append(v)
        elif hasattr(ws.cell(rr, col).value, 'year'):
            parts.append(str(ws.cell(rr, col).value.year))
    return " ".join(parts)


def _year_columns_v2(ws, header_row):
    """Find columns with 4-digit years in their headers."""
    out = []
    for c in range(1, ws.max_column + 1):
        text = _header_text_v2(ws, header_row, c)
        years = _YEAR.findall(text)
        if years:
            out.append((c, max(int(y) for y in years)))
    return out


def _value_columns_v2(ws, header_row, label_col):
    """Enhanced value column detection with 5 priority levels."""
    # Priority 1: Year-bearing headers
    year_cols = _year_columns_v2(ws, header_row)
    if year_cols and len(year_cols) >= 1:
        year_cols.sort(key=lambda x: x[1], reverse=True)
        cy = year_cols[0][0]
        py = year_cols[1][0] if len(year_cols) > 1 else None
        return cy, py

    # Priority 2: CY/PY wording
    cy = py = None
    for c in range(label_col + 1, ws.max_column + 1):
        text = normalize_label(_header_text_v2(ws, header_row, c))
        if cy is None and any(w in text for w in _CY_WORDS):
            cy = c
        elif py is None and any(w in text for w in _PY_WORDS):
            py = c
    if cy is not None:
        if py is None and cy + 1 <= ws.max_column:
            next_text = normalize_label(_header_text_v2(ws, header_row, cy + 1))
            if any(w in next_text for w in _PY_WORDS):
                py = cy + 1
        return cy, py

    # Priority 3: Amount indicators
    amount_cols = []
    for c in range(label_col + 1, ws.max_column + 1):
        text = _header_text_v2(ws, header_row, c)
        if _AMOUNT_INDICATORS.search(text):
            amount_cols.append(c)
    if len(amount_cols) >= 2:
        return amount_cols[0], amount_cols[1]
    elif len(amount_cols) == 1 and amount_cols[0] + 1 <= ws.max_column:
        return amount_cols[0], amount_cols[0] + 1

    # Priority 4: First two numeric-heavy columns right of label
    numeric_cols = []
    for c in range(label_col + 1, ws.max_column + 1):
        n = sum(1 for r in range(header_row + 1,
                                min(header_row + 30, ws.max_row) + 1)
                if parse_decimal(ws.cell(r, c).value) is not None)
        if n >= _MIN_NUMERIC_FOR_VALUE_COL:
            numeric_cols.append((c, n))
    if len(numeric_cols) >= 2:
        numeric_cols.sort(key=lambda x: x[1], reverse=True)
        return numeric_cols[0][0], numeric_cols[1][0]
    elif len(numeric_cols) == 1:
        return numeric_cols[0][0], None

    # Priority 5: Tally fallback — columns F, G, H
    if label_col <= 3:
        tally_cols = []
        for c in range(5, min(9, ws.max_column + 1)):
            n = sum(1 for r in range(header_row + 1,
                                    min(header_row + 30, ws.max_row) + 1)
                    if parse_decimal(ws.cell(r, c).value) is not None)
            if n >= 2:
                tally_cols.append((c, n))
        if len(tally_cols) >= 2:
            return tally_cols[0][0], tally_cols[1][0]
        elif len(tally_cols) == 1:
            return tally_cols[0][0], None

    return None, None


# ── Structural row filtering (B4) ───────────────────────────────────────

def _is_structural_row(label):
    """Check if a label is a structural header/subtotal, not a data line."""
    if not label or not label.strip():
        return False
    norm = normalize_label(label)
    if not norm:
        return False
    if re.match(r"^\d+(\.\d+)?$", norm):
        return False
    if _STRUCTURAL_LABELS.match(norm):
        return True
    if re.match(r"^[ivx]+\.?$", norm):
        return True
    if re.match(r"^\d+\.?$", norm) and len(norm) <= 3:
        return True
    return False


def _classify_row(label, cy_val, py_val):
    """Classify a row as 'data', 'structural', or 'blank'."""
    if not label and cy_val is None and py_val is None:
        return "blank"
    if not label or _is_structural_row(label):
        if cy_val is not None or py_val is not None:
            return "subtotal"
        return "structural"
    return "data"


# ── Tally detection (B8) ───────────────────────────────────────────────

def _detect_tally_format(ws):
    """Heuristic detection of Tally-exported Excel files."""
    for r in range(1, min(5, ws.max_row) + 1):
        for c in range(1, 3):
            v = _read_merged_text(ws, r, c)
            if "particulars" in normalize_label(v):
                for vc in range(5, min(9, ws.max_column + 1)):
                    if parse_decimal(ws.cell(r + 1, vc).value) is not None:
                        return True
    for r in range(1, min(6, ws.max_row) + 1):
        for c in range(1, min(12, ws.max_column) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and _TALLY_MARKERS.search(v):
                return True
    return False


# ── Note-sheet boundary detection (B5) ──────────────────────────────────

def _is_note_sheet(ws_title, ws):
    """Determine if a worksheet is a note/disclosure schedule."""
    norm = normalize_label(ws_title)
    if _section_for_sheet(ws_title):
        return False
    for pattern in _NOTE_SHEET_PATTERNS:
        if pattern in norm:
            return True
    if re.match(r"^(note|schedule|annexure)\s+\d", norm):
        return True
    if ws.max_row <= 2:
        return False
    text_count, num_count = 0, 0
    for r in range(1, min(15, ws.max_row) + 1):
        for c in range(1, min(6, ws.max_column) + 1):
            v = ws.cell(r, c).value
            if v is None:
                continue
            if isinstance(v, str) and v.strip():
                text_count += 1
            elif parse_decimal(v) is not None:
                num_count += 1
    if text_count > num_count * 3 and text_count > 5:
        return True
    return False


def _section_for_sheet(title):
    n = normalize_label(title)
    for pattern in _NOTE_SHEET_PATTERNS:
        if pattern in n:
            return None
    best = None
    for section, aliases in _SECTION_ALIASES.items():
        for a in aliases:
            an = normalize_label(a)
            if n == an:
                return section
            if an and f" {an} " in f" {n} ":
                if best is None or len(an) > len(best[1]):
                    best = (section, an)
    return best[0] if best else None


def _note_column_v2(ws, header_row):
    for c in range(1, ws.max_column + 1):
        text = normalize_label(_header_text_v2(ws, header_row, c))
        if "note" in text or "schedule" in text:
            return c
    return None


# ── Row-level extraction report (B9) ─────────────────────────────────────

@dataclass
class ExtractionRow:
    """One extracted row with full provenance and confidence."""
    row_num: int
    sheet: str
    label: str
    row_type: str
    cy_value: Optional[str]
    py_value: Optional[str]
    cy_source: Optional[str]
    py_source: Optional[str]
    note_ref: Optional[str]
    confidence_level: str
    confidence_issues: List[str]

    def to_dict(self):
        return asdict(self)


def extract_sheet_v2(ws, document, section):
    """Extract one statement worksheet. Returns (line_items, report_rows)."""
    header_row, label_col = _find_header_row_v2(ws)
    if header_row is None:
        return [], []
    cy_col, py_col = _value_columns_v2(ws, header_row, label_col)
    note_col = _note_column_v2(ws, header_row)
    data_rows = list(range(header_row + 1, ws.max_row + 1))
    sheet_issues = _sheet_level_issues(ws, header_row, cy_col, py_col, data_rows)

    items = []
    report_rows = []
    for r in range(header_row + 1, ws.max_row + 1):
        label_raw = _read_merged_text(ws, r, label_col)
        label = label_raw.strip() if label_raw else ""
        cy = parse_decimal(ws.cell(r, cy_col).value) if cy_col else None
        py = parse_decimal(ws.cell(r, py_col).value) if py_col else None
        note = ws.cell(r, note_col).value if note_col else None

        row_type = _classify_row(label, cy, py)
        if row_type == "blank":
            continue

        cy_conf, cy_issues = _cell_confidence(ws, r, cy_col, True) if cy_col else (0.0, ["no CY column"])
        py_conf, py_issues = _cell_confidence(ws, r, py_col, True) if py_col else (0.0, ["no PY column"])
        all_issues = cy_issues + py_issues + sheet_issues
        conf = ExtractionConfidence(
            cy_conf=cy_conf if cy is not None else 1.0,
            py_conf=py_conf if py is not None else 1.0,
            issues=all_issues)

        cy_src = SourceRef(document, ws.title, f"{get_column_letter(cy_col)}{r}") if cy is not None else None
        py_src = SourceRef(document, ws.title, f"{get_column_letter(py_col)}{r}") if py is not None else None
        note_str = str(note).strip() if note not in (None, "") else None

        items.append(LineItem(
            label=label, section=section,
            cy_value=cy, py_value=py,
            cy_source=cy_src, py_source=py_src,
            note_ref=note_str, row=r))

        report_rows.append(ExtractionRow(
            row_num=r, sheet=ws.title, label=label,
            row_type=row_type,
            cy_value=str(cy) if cy is not None else None,
            py_value=str(py) if py is not None else None,
            cy_source=f"{ws.title}!{get_column_letter(cy_col)}{r}" if cy is not None else None,
            py_source=f"{ws.title}!{get_column_letter(py_col)}{r}" if py is not None else None,
            note_ref=note_str,
            confidence_level=conf.level,
            confidence_issues=all_issues))

    return items, report_rows


# ── Public API ───────────────────────────────────────────────────────────

def extract_statements(xlsx_path):
    """Extract BS/PL/CFS. Backwards-compatible v1 API using v2 internally."""
    document = os.path.basename(xlsx_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    line_items, sections_found = [], {}
    try:
        for ws in wb.worksheets:
            if _is_note_sheet(ws.title, ws):
                continue
            section = _section_for_sheet(ws.title)
            if section is None or section in sections_found:
                continue
            items, _ = extract_sheet_v2(ws, document, section)
            if items:
                sections_found[section] = ws.title
                line_items.extend(items)
    finally:
        wb.close()
    return ExtractionResult(document=document, line_items=line_items,
                            meta={"sections": sections_found})


def extract_with_report(xlsx_path):
    """Extract BS/PL/CFS and return LineItems + per-row report for preview (B7)."""
    document = os.path.basename(xlsx_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    line_items, report_rows, sections_found = [], [], {}
    sheets_analysed = []
    try:
        for ws in wb.worksheets:
            if _is_note_sheet(ws.title, ws):
                continue
            section = _section_for_sheet(ws.title)
            if section is None or section in sections_found:
                continue
            items, rows = extract_sheet_v2(ws, document, section)
            sheets_analysed.append({
                "sheet": ws.title, "section": section,
                "rows": len(items), "is_tally": _detect_tally_format(ws),
            })
            if items:
                sections_found[section] = ws.title
                line_items.extend(items)
                report_rows.extend(rows)
    finally:
        wb.close()
    return {
        "line_items": [
            {"label": li.label, "section": li.section,
             "cy_value": str(li.cy_value) if li.cy_value is not None else None,
             "py_value": str(li.py_value) if li.py_value is not None else None,
             "source": f"{li.cy_source.sheet}!{li.cy_source.cell}"
                            if li.cy_source else None,
             "note_ref": li.note_ref, "row": li.row}
            for li in line_items
        ],
        "report_rows": [r.to_dict() for r in report_rows],
        "sections_found": sections_found,
        "scale_hint": detect_scale_hint(xlsx_path),
        "sheets_analysed": sheets_analysed,
    }


# Scale detection (unchanged from v1)
_SCALE_PHRASES = [
    ("in crores", 10000000), ("in crore", 10000000),
    ("in lakhs", 100000), ("in lacs", 100000), ("in lakh", 100000),
    ("in millions", 1000000), ("in million", 1000000),
    ("in thousands", 1000), ("in thousand", 1000),
    ("in '000", 1000), ("in 000", 1000), ("in `000", 1000),
    ("in hundreds", 100),
]


def detect_scale_hint(xlsx_path):
    """Scan statement headers for a declared presentation scale."""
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

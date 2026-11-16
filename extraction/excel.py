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

from openpyxl.utils import get_column_letter

from extraction.model import LineItem, SourceRef, ExtractionResult, parse_decimal
from matcher.normalize import normalize_label
from extraction.grid import open_book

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
HEADER_LABELS = {"particulars", "particular", "description", "descriptions",
                  "line item", "line items", "details", "head", "heads",
                  "head of account", "particulars of assets and liabilities"}
# words that mark a value column when no 4-digit year is present
_CY_WORDS = ("current year", "current period", "this year", "as at current")
_PY_WORDS = ("previous year", "prior year", "preceding year", "last year",
             "comparative")
_HEADER_SCAN_ROWS = 40          # long company-address blocks sit above it
_MIN_NUMERIC_FOR_VALUE_COL = 3      # numeric cells needed to treat a col as values


# what each statement's own headings say, for sheets whose NAME doesn't
# ("Sheet1", "B-S 31.03.2025"): every group needs one phrase present
_CONTENT_SIGNS = {
    "BS": (("equity and liabilities", "sources of funds", "liabilities"),
           ("assets", "application of funds")),
    "PL": (("profit before tax", "profit before taxation", "profit loss before tax"),
           ("revenue from operations", "total income", "total revenue", "total expenses")),
    "CFS": (("operating activities",), ("investing activities", "financing activities")),
}
_EXACT_HEADING = {"BS"}      # BS phrases must BE a heading row, not inside a line


def content_section(ws, start=1, end=None):
    """The statement a block of a sheet is, judged by its own headings —
    or None. BS needs heading rows 'Equity and liabilities' + 'Assets'; P&L
    'profit before tax' + a revenue/expenses line; cash flow operating +
    investing/financing activities."""
    end = min(end or ws.max_row, ws.max_row)
    texts = set()
    for r in range(start, end + 1):
        for c in range(1, min(ws.max_column, 10) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and v.strip():
                texts.add(normalize_label(v))
    hits = []
    for sec, groups in _CONTENT_SIGNS.items():
        def found(phrase):
            return phrase in texts if sec in _EXACT_HEADING else any(
                phrase in t for t in texts)
        if all(any(found(ph) for ph in g) for g in groups):
            hits.append(sec)
    return hits[0] if len(hits) == 1 else None


def sheet_blocks(ws) -> list:
    """[(header_row, label_col, statement or None)] — a sheet split at each
    header row, every block judged by its own headings (title rows above its
    header included). One sheet can hold all three statements."""
    out, start = [], 1
    while start <= ws.max_row:
        hr, lc = _find_header_row(ws, start)
        if hr is None:
            break
        end = _statement_end(ws, hr)
        out.append((hr, lc, content_section(ws, start, end)))
        start = end + 1
    return out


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


# a value column's own heading when the sheet has no "Particulars" cell
_AMOUNT_HEADER = re.compile(r"\b(amount|amounts|rs|rupees|inr|figures)\b|₹")


def _amount_header_cols(ws, header_row, after_col=0) -> list:
    return [c for c in range(after_col + 1, ws.max_column + 1)
            if _AMOUNT_HEADER.search(normalize_label(_header_text(ws, header_row, c))
                                     + (" ₹" if "₹" in _header_text(ws, header_row, c) else ""))]


def _find_header_row(ws, start=1):
    """(header row, label column). The row with the 'Particulars'-style cell;
    failing that (HPL's cash flow has none), the first row heading an amount
    column ("Amount (Rs.)"), with the leftmost column of label text below it
    as the label column."""
    stop = min(start + _HEADER_SCAN_ROWS - 1, ws.max_row)
    for r in range(start, stop + 1):
        for c in range(1, ws.max_column + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) in HEADER_LABELS:
                return r, c
    for r in range(start, stop + 1):
        amt = [c for c in range(1, ws.max_column + 1)          # this row only
               if isinstance(ws.cell(r, c).value, str)
               and _AMOUNT_HEADER.search(normalize_label(ws.cell(r, c).value)
                                         + (" ₹" if "₹" in ws.cell(r, c).value else ""))]
        if not amt:
            continue
        for c in range(1, amt[0]):
            texts = sum(1 for rr in range(r + 1, min(r + 40, ws.max_row) + 1)
                        if isinstance(ws.cell(rr, c).value, str)
                        and ws.cell(rr, c).value.strip())
            if texts >= _MIN_NUMERIC_FOR_VALUE_COL:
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
        cy, cy_year = year_cols[0]
        # the prior year is the newest year OLDER than the current one — a
        # second column dated the same year is another block (a "T" balance
        # sheet's assets side), never the comparative
        py = next((c for c, y in year_cols if y < cy_year), None)
        return cy, py

    cy = py = None
    for c in range(label_col + 1, ws.max_column + 1):
        text = normalize_label(_header_text(ws, header_row, c))
        if cy is None and any(w in text for w in _CY_WORDS):
            cy = c
        elif py is None and any(w in text for w in _PY_WORDS):
            py = c
    if cy is not None:
        return cy, py

    # columns headed "Amount (Rs.)": left to right, current year then previous
    amt = _amount_header_cols(ws, header_row, label_col)
    if amt:
        return amt[0], (amt[1] if len(amt) > 1 else None)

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


def _inner_column(ws, header_row, label_col, year_col, taken, side=-1):
    """The header-less column beside a year's value column that carries the
    rest of that year's figures — Indian layouts split line items and
    subtotals over two columns under one heading (Skynet: items one column
    LEFT of the dated column; HPL's single-year cash flow: subtotals one
    column RIGHT of "Amount (Rs.)"). None unless it is unheaded, not already
    a value/note column, and holds real amounts (not note numbers)."""
    if not year_col:
        return None
    c = year_col + side
    if c <= label_col or c in taken or \
            normalize_label(_header_text(ws, header_row, c)):
        return None
    vals = [parse_decimal(ws.cell(r, c).value)
            for r in range(header_row + 1, _statement_end(ws, header_row) + 1)]
    vals = [abs(v) for v in vals if v is not None]
    if len(vals) >= _MIN_NUMERIC_FOR_VALUE_COL and any(
            v > 100 or v != v.to_integral_value() for v in vals):
        return c                               # amounts, not note/serial numbers
    return None


OUTLINE = re.compile(r"^\(?(?:[A-Za-z]|[ivxlcdmIVXLCDM]{1,5}|\d{1,2})[).]?$")


def _statement_end(ws, header_row) -> int:
    """Last row of the statement: sheets often carry the notes underneath as
    another table, which starts with its own 'Particulars' header row."""
    for r in range(header_row + 2, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 10) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) in HEADER_LABELS:
                return r - 1
    return ws.max_row


def _second_block(ws, header_row, cy, py):
    """A side-by-side ("T") balance sheet: liabilities on the left, assets on
    the right, each with its own labels and year columns. The right block is
    a label column followed by columns dated the SAME years as cy/py.
    Returns {label, cy, py} or None."""
    years = dict(_year_columns(ws, header_row))
    if not cy or cy not in years:
        return None
    right = max(c for c in (cy, py) if c)
    cy2 = next((c for c in sorted(years) if c > right and years[c] == years[cy]), None)
    if cy2 is None:
        return None
    py2 = next((c for c in sorted(years) if c > cy2 and py and years[c] == years[py]), None)
    end = _statement_end(ws, header_row)
    for lab in range(cy2 - 1, right, -1):          # nearest label column left of cy2
        head = ws.cell(header_row, lab).value
        texts = sum(1 for r in range(header_row + 1, end + 1)
                    if isinstance(ws.cell(r, lab).value, str) and ws.cell(r, lab).value.strip())
        if (isinstance(head, str) and normalize_label(head) in HEADER_LABELS) or texts >= 2:
            return {"label": lab, "cy": cy2, "py": py2}
    return None


def statement_columns(ws, header_row, label_col) -> dict:
    """Where each kind of figure sits on a statement sheet — the single source
    for extraction AND the tie-out gate, so the gate can never be scoped by a
    layout reading the extractor didn't also use."""
    cy, py = _value_columns(ws, header_row, label_col)
    note = _note_column(ws, header_row)
    taken = {cy, py, note}
    return {"cy": cy, "py": py, "note": note,
            "block2": _second_block(ws, header_row, cy, py),
            "last_row": _statement_end(ws, header_row),
            "cy_inner": _inner_column(ws, header_row, label_col, cy, taken)
            # one-year statement: no PY column, so no CY − PY working column
            # to mistake for subtotals on the right
            or (_inner_column(ws, header_row, label_col, cy, taken, side=+1)
                if py is None else None),
            "py_inner": _inner_column(ws, header_row, label_col, py, taken)}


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


_STATED_YEAR = re.compile(r"31\s*(?:st)?\s*(?:March|Mar)\s*[,.]?\s*((?:19|20)\d{2})",
                          re.IGNORECASE)
_STATED_YEAR_NUM = re.compile(r"\b31[./-]0?3[./-]((?:19|20)\d{2})\b")


def _statement_year(ws, header_row=None):
    """The year a statement sheet says it is as at — '31 March 2025',
    '31.03.2025', or a date cell — read from its title rows and header row.
    The latest year wins (the current-year column); None when the sheet states
    no full date (a bare 'FY 2024-25' is never guessed at)."""
    rows = set(range(1, min(12, ws.max_row) + 1))
    if header_row:
        rows.add(header_row)
    found = []
    for r in sorted(rows):
        for c in range(1, min(ws.max_column, 12) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str):
                found += [int(y) for y in _STATED_YEAR.findall(v)]
                found += [int(y) for y in _STATED_YEAR_NUM.findall(v)]
            elif hasattr(v, "year"):
                found.append(v.year)
    return max(found) if found else None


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


def extract_sheet(ws, document: str, section: str, header=None) -> list:
    """Extract one statement worksheet (or, given header=(row, col), the block
    of a sheet starting there) into LineItems with coordinates."""
    header_row, label_col = header or _find_header_row(ws)
    if header_row is None:
        return []
    cols = statement_columns(ws, header_row, label_col)
    cy_col, py_col, note_col = cols["cy"], cols["py"], cols["note"]

    # label may sit right of the "Particulars" header column (indented layouts
    # put section heads in one column and line items 1-2 columns further in),
    # so fall back to the rightmost text cell left of the value columns
    first_val_col = min(c for c in (cy_col, py_col, cols["cy_inner"],
                                     cols["py_inner"]) if c) \
        if (cy_col or py_col) else ws.max_column + 1

    def _figure(r, col, inner):
        """(value, column) — the year column's cell, else its inner column's."""
        for c in (col, inner):
            v = parse_decimal(ws.cell(r, c).value) if c else None
            if v is not None:
                return v, c
        return None, col

    def _row_label(r):
        v = ws.cell(r, label_col).value
        if isinstance(v, str) and v.strip() and not OUTLINE.match(v.strip()):
            return " ".join(v.split())           # in-cell line breaks too
        for c in range(first_val_col - 1, 0, -1):
            if c in (label_col, note_col):
                continue                     # note refs ("B", "3a") aren't labels
            v = ws.cell(r, c).value
            if isinstance(v, str) and v.strip() and not OUTLINE.match(v.strip()):
                return " ".join(v.split())
        v = ws.cell(r, label_col).value          # only an outline marker here
        return v.strip() if isinstance(v, str) else ""

    items = []
    for r in range(header_row + 1, cols["last_row"] + 1):
        label = _row_label(r)
        cy, cy_c = _figure(r, cy_col, cols["cy_inner"])
        py, py_c = _figure(r, py_col, cols["py_inner"])
        note = ws.cell(r, note_col).value if note_col else None
        if not label and cy is None and py is None:
            continue                                  # blank spacer row
        items.append(LineItem(
            label=label, section=section, cy_value=cy, py_value=py,
            cy_source=SourceRef(document, ws.title,
                                f"{get_column_letter(cy_c)}{r}") if cy is not None else None,
            py_source=SourceRef(document, ws.title,
                                f"{get_column_letter(py_c)}{r}") if py is not None else None,
            note_ref=str(note).strip() if note not in (None, "") else None,
            row=r))
    b2 = cols["block2"]
    for r in range(header_row + 1, cols["last_row"] + 1) if b2 else ():
        v = ws.cell(r, b2["label"]).value
        label = " ".join(v.split()) if isinstance(v, str) else ""
        if OUTLINE.match(label):
            label = ""
        cy, cy_c = _figure(r, b2["cy"], None)
        py, py_c = _figure(r, b2["py"], None)
        if not label and cy is None and py is None:
            continue
        items.append(LineItem(
            label=label, section=section, cy_value=cy, py_value=py,
            cy_source=SourceRef(document, ws.title,
                                f"{get_column_letter(cy_c)}{r}") if cy is not None else None,
            py_source=SourceRef(document, ws.title,
                                f"{get_column_letter(py_c)}{r}") if py is not None else None,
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
    wb = open_book(xlsx_path)
    line_items, sections_found = [], {}
    years = {}                                   # section -> the year it is headed
    picked = {}                                  # sheet title -> sections picked
    for sec, o in overrides.items():
        if o and o.get("sheet"):
            picked.setdefault(o["sheet"], []).append(sec)
    headers = {}
    try:
        for ws in wb.worksheets:
            # the CS's pick wins whatever the sheet is called; else its name;
            # else (no name match) what its blocks' own headings say, for a
            # section no named sheet has supplied
            targets = []
            if ws.title in picked:
                secs = picked[ws.title]
                if len(secs) == 1 and _section_for_sheet(ws.title):
                    targets = [(secs[0], None)]
                else:
                    blocks = sheet_blocks(ws)
                    for sec in secs:
                        hdr = next(((hr, lc) for hr, lc, bs in blocks if bs == sec), None)
                        if hdr is None and len(secs) == 1 and blocks:
                            hdr = blocks[0][:2]
                        if hdr:
                            targets.append((sec, hdr))
            else:
                sec = _section_for_sheet(ws.title)
                if sec is not None:
                    if sec not in overrides and sec not in sections_found:
                        targets = [(sec, None)]
                elif not overrides:
                    for hr, lc, bs in sheet_blocks(ws):
                        if bs and bs not in sections_found and all(bs != t for t, _ in targets):
                            targets.append((bs, (hr, lc)))
            for section, hdr in targets:
                pick = overrides.get(section)
                items = extract_sheet(ws, document, section, hdr)
                if not items:
                    continue
                scale = int((pick or {}).get("scale") or 1)
                if scale != 1:
                    for li in items:
                        if li.cy_value is not None:
                            li.cy_value *= scale
                        if li.py_value is not None:
                            li.py_value *= scale
                sections_found[section] = ws.title
                headers[section] = hdr
                year = _statement_year(ws, hdr[0] if hdr else None)
                if year:
                    years[section] = year
                line_items.extend(items)
    finally:
        wb.close()
    return ExtractionResult(document=document, line_items=line_items,
                            meta={"sections": sections_found, "headers": headers,
                                  "years": years})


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
    wb = open_book(xlsx_path)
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


def display_divisor(number_format: str) -> int:
    """How much Excel shrinks a number for display: each comma directly after
    the last digit placeholder divides by 1000 ('#,##0,' shows 303,974,723 as
    303,975). The cell still STORES the full value."""
    sec = (number_format or "").split(";")[0]
    sec = re.sub(r'"[^"]*"|\\.|[_*].', "", sec)     # literals, escapes, padding
    m = re.search(r"[0#?](,+)[^0#?]*$", sec)
    return 1000 ** len(m.group(1)) if m else 1


def _sheet_display_divisor(ws, header_row, label_col) -> int:
    """The display divisor most of a statement's amount cells use."""
    from collections import Counter
    cols = statement_columns(ws, header_row, label_col)
    votes = Counter()
    for c in {cols[k] for k in ("cy", "py", "cy_inner", "py_inner")} - {None}:
        for r in range(header_row + 1, cols["last_row"] + 1):
            cell = ws.cell(r, c)
            v = parse_decimal(cell.value)
            if v is not None and abs(v) >= 1000:
                votes[display_divisor(cell.number_format)] += 1
    return votes.most_common(1)[0][0] if votes else 1


def section_sheet_candidates(xlsx_path: str) -> dict:
    """Every sheet that could BE each statement, for the CS to choose from.

    Same title detection as extraction, but it keeps ALL matches instead of the
    first: real workbooks carry the same statement twice at different scales
    ("Balance Sheet In Lakh" and "Balance Sheet"). Note-schedule sheets match
    the same aliases ("Note PL") but are never a primary statement — they are
    read by extraction/notes.py — so they are excluded here.

    {"BS": [{"sheet", "factor", "phrase", "years", "display_divisor",
             "suggested"}, ...], "PL": [...], "CFS": [...]}
    factor/phrase are the sheet's own declared scale (None when undeclared);
    years are the 4-digit years in its column headers (else its title rows),
    newest first; suggested is the scale the CELLS are in (see
    display_divisor) — the default the CS confirms."""
    out = {"BS": [], "PL": [], "CFS": []}
    wb = open_book(xlsx_path)
    try:
        for ws in wb.worksheets:
            if {"note", "notes"} & set(normalize_label(ws.title).split()):
                continue                            # note schedules, never a statement
            named = _section_for_sheet(ws.title)
            found = ([(named, "name", None)] if named else
                     [(bs, "contents", (hr, lc)) for hr, lc, bs in sheet_blocks(ws) if bs])
            for section, detected, hdr in found:
                _add_candidate(out, ws, section, detected, hdr)
    finally:
        wb.close()
    return out


def _add_candidate(out, ws, section, detected, hdr):
    """One sheet (or block of a sheet) offered for a statement, with its
    years, declared scale and the scale its cells are actually in."""
    if any(c["sheet"] == ws.title for c in out[section]):
        return
    hint = sheet_scale_hint(ws) or {}
    header_row, label_col = hdr or _find_header_row(ws)
    years = sorted({y for _, y in _year_columns(ws, header_row)},
                   reverse=True) if header_row else []
    if not years:                   # "…year ended 31st March 2023" title
        years = sorted({int(y) for r in range(1, (header_row or 13))
                        for c in range(1, 11)
                        if isinstance(ws.cell(r, c).value, str)
                        for y in _YEAR.findall(ws.cell(r, c).value)},
                       reverse=True)[:1]
    divisor = _sheet_display_divisor(ws, header_row, label_col) if header_row else 1
    out[section].append({
        "sheet": ws.title, "detected": detected, "factor": hint.get("factor"),
        "phrase": hint.get("phrase"), "years": years,
        "display_divisor": divisor,
        # what the CELLS hold: Excel display scaling ('#,##0,') shows
        # thousands while storing full rupees — read those as-is
        "suggested": 1 if divisor > 1 else (hint.get("factor") or 1)})


# ---- labels wrapped over two rows ----------------------------------------
_CONNECTORS = {"and", "or", "of", "to", "for", "from", "with", "in", "on", "&"}
_LINE_REF = re.compile(r"^\(?\s*[ivxlc]+\s*(?:[-+/]\s*[ivxlc]+\s*)*\)?$", re.I)
_STOPWORDS = {"and", "of", "the", "in", "on", "for", "to", "a", "an", "from", "or"}
_HAS_LINE_REF = re.compile(r"\(\s*[ivxlc]+\s*[-+/]\s*[ivxlc]+\s*\)", re.I)


def label_key(text: str) -> tuple:
    """A label's content words in order — stopwords and line references like
    "(III-IV)" dropped — the form a wrapped label shares with its taxonomy
    label ("…Work-in-progress" + "and Stock-in-Trade")."""
    return tuple(t for t in normalize_label(text).split()
                 if t not in _STOPWORDS and not re.fullmatch(r"[ivx]+|\d+", t))


def _figures(li):
    return [v for v in (li.cy_value, li.py_value) if v not in (None, 0)]


def _continues(prev, cur, known) -> bool:
    if _figures(prev) and _figures(cur):
        return False                        # two real lines, each with figures
    p, c = prev.label.strip(), cur.label.strip()
    if not p or not c:
        return False
    if c.split()[0].lower() in _CONNECTORS or _LINE_REF.match(c):
        return True                         # "and Stock-in-Trade", "(III-IV)"
    if p[-1] in ",-&" or p.split()[-1].lower() in _CONNECTORS:
        return True                         # "Finished goods, " / "… and"
    heading = p.endswith(":") or p.isupper()
    if not prev.has_value() and not heading and _HAS_LINE_REF.search(c):
        return True     # "Profit before Exceptional Extraordinary" / "Items and tax (III-IV)"
    # together they ARE a taxonomy label — only when the second row sits in the
    # figure columns (a bare heading below a total, "TOTAL" / "ASSETS", never)
    return cur.has_value() and label_key(f"{p} {c}") in known


def merge_wrapped_labels(items: list, known_labels=frozenset()) -> list:
    """Join a line item's label that the workbook wrapped over two rows into
    one line, keeping the row that carries the figures (the audit: Syeds'
    "…Work-in-progress" / "and Stock-in-Trade" split mapped the 297,980,292
    to the wrong element). Rows merge only when adjacent, in one statement,
    at most one carries a non-zero figure, and the second plainly continues
    the first — or the two together spell a taxonomy label (known_labels:
    label_key()s of the taxonomy's labels). Run before with_values() so
    figure-less first rows still count."""
    from dataclasses import replace
    out = []
    for li in items:
        prev = out[-1] if out else None
        if (prev is not None and prev.section == li.section and prev.row
                and li.row == prev.row + 1 and _continues(prev, li, known_labels)):
            keep = li if (_figures(li) or (not _figures(prev) and li.has_value())) \
                else prev
            out[-1] = replace(keep, label=f"{prev.label.strip()} {li.label.strip()}")
        else:
            out.append(li)
    return out

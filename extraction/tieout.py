"""
Extraction tie-out gate — proves completeness instead of hoping for it.

A financial statement is a self-checking document: every figure lives in a
year column. So after extraction we re-scan every year-headered column of
each statement sheet and demand that every non-zero figure was captured as
some line item's CY/PY value. Anything left over is reported cell-by-cell
("BS!I17 holds 4,58,88,009 we did not extract") — the direct answer to
"did we miss anything?".

Every amount column of the statement body is scanned — not just the columns
extraction chose — so a misread layout cannot vouch for itself. Columns for
years we deliberately do not file (prior-prior year comparatives) are
informational; figures right of the statement (a CY − PY working column, an
unlabelled column) are listed for the CS to check.
"""

from dataclasses import dataclass, field

from openpyxl.utils import get_column_letter

from extraction.excel import (extract_statements, _find_header_row,
                              _year_columns, statement_columns)
from extraction.model import parse_decimal
from extraction.grid import open_book

_AMOUNT_MIN = 100      # a column whose figures never exceed this (and are
                       # whole) holds serial/note numbers, not amounts


@dataclass
class SheetTieout:
    sheet: str
    section: str
    scanned_cols: list                  # column letters checked cell-by-cell
    missed: list = field(default_factory=list)      # [{cell, value}]
    ignored_year_cols: list = field(default_factory=list)  # [{col, year}]
    extra_cols: list = field(default_factory=list)  # [{col, count, kind}]
    uncached: list = field(default_factory=list)    # formula cells, no result


def _numbers(ws, header_row, c, last_row):
    return [(r, v) for r in range(header_row + 1, last_row + 1)
            for v in [parse_decimal(ws.cell(r, c).value)] if v is not None]


def _is_amounts(nums) -> bool:
    return any(abs(v) > _AMOUNT_MIN or v != v.to_integral_value() for _, v in nums)


def _is_difference(ws, cols, nums) -> bool:
    """A working column holding CY − PY (either sign) on most of its rows."""
    def fig(r, a, b):
        for c in (a, b):
            v = parse_decimal(ws.cell(r, c).value) if c else None
            if v is not None:
                return v
        return None
    hits = total = 0
    for r, v in nums:
        if v == 0:
            continue
        total += 1
        cy, py = fig(r, cols["cy"], cols["cy_inner"]), fig(r, cols["py"], cols["py_inner"])
        if cy is not None and py is not None and abs(abs(v) - abs(cy - py)) <= 1:
            hits += 1
    return total > 0 and hits >= 0.8 * total


def _scan_sheet(ws, section, captured, header_row, label_col):
    """Check EVERY amount column of the statement body (label column ..
    last year column) against the captured-cell set — not only the columns
    extraction chose, so a misread layout cannot vouch for itself. Older-year
    columns are informational; figures right of the statement are listed."""
    cols = statement_columns(ws, header_row, label_col)
    year_cols = _year_columns(ws, header_row)
    filed = {cols["cy"], cols["py"]} - {None}
    filed_years = [y for c, y in year_cols if c in filed]
    # only a column dated BEFORE the years we file is an older comparative;
    # one dated with a filed year that we didn't read is a second block of
    # the statement (a "T" balance sheet's assets side) — its figures count
    older = {c: y for c, y in year_cols
             if c not in filed and filed_years and y < min(filed_years)}
    same_year = {c for c, y in year_cols if c not in filed and c not in older}
    body = filed | ({cols["cy_inner"], cols["py_inner"]} - {None})
    last = max(body) if body else label_col
    rep = SheetTieout(sheet=ws.title, section=section, scanned_cols=[],
                      ignored_year_cols=[{"col": get_column_letter(c), "year": y}
                                         for c, y in sorted(older.items())])
    for c in range(label_col + 1, ws.max_column + 1):
        if c in older or c == cols["note"]:
            continue
        nums = _numbers(ws, header_row, c, cols["last_row"])
        if not nums or not _is_amounts(nums):
            continue
        if c > last and c not in same_year:
            rep.extra_cols.append({"col": get_column_letter(c), "count": len(nums),
                                   "kind": "difference" if _is_difference(ws, cols, nums)
                                   else "unlabelled"})
            continue
        rep.scanned_cols.append(get_column_letter(c))
        for r, v in nums:
            if v == 0:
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

    wb = open_book(xlsx_path)
    sheets = []
    try:
        by_title = {ws.title: ws for ws in wb.worksheets}
        for section, title in result.meta.get("sections", {}).items():
            ws = by_title.get(title)
            if ws is None:
                continue
            header_row, label_col = (result.meta.get("headers", {}).get(section)
                                     or _find_header_row(ws))   # its block's header
            if header_row is None:
                continue
            rep = _scan_sheet(ws, section, captured, header_row, label_col)
            # formulas saved without results read as empty: a statement with
            # no figures read at all is the symptom — only then pay for a
            # second (formula) read of the workbook to say why
            if not any(sh == title for sh, _ in captured):
                last = statement_columns(ws, header_row, label_col)["last_row"]
                rep.uncached = sorted(f"{get_column_letter(c)}{r}" for r, c
                                      in wb.uncached_formulas(title) if r <= last)
            sheets.append(rep)
    finally:
        wb.close()

    found = set(result.meta.get("sections", {}))
    missing = sorted({"BS", "PL", "CFS"} - found)
    return {"complete": all(not s.missed and not s.uncached for s in sheets),
            "missing_sections": missing,
            "sheets": [{"sheet": s.sheet, "section": s.section,
                        "scanned_cols": s.scanned_cols, "missed": s.missed,
                        "ignored_year_cols": s.ignored_year_cols,
                        "extra_cols": s.extra_cols, "uncached": s.uncached}
                       for s in sheets]}

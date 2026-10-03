"""
Note-schedule extraction (Phase 7).

The primary statements (BS/PL/CFS) carry one figure per line; the *notes*
break those figures down — share capital by class, reserves by component, PPE
movement, etc. — and those breakdowns are what populate the dimensional
contexts in the filing. This module reads them deterministically, one note at
a time, each figure keeping its source cell (Guardrail 6 / rule 5).

First note: share capital. The number of shares is taken as value ÷ par value
(the prose share counts are often mistyped); this is exactly how the figure is
reported in the instance and reconciles to the golden.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from openpyxl.utils import get_column_letter

from extraction.model import SourceRef, parse_decimal
from matcher.normalize import normalize_label
from extraction.grid import open_book

_YEAR = re.compile(r"(?:19|20)\d{2}")
_PAR = re.compile(r"(?:face value|par value)\s*of\s*rs\.?\s*([\d,]+)", re.I)


@dataclass
class ShareCapitalNote:
    class_label: str                 # e.g. "Equity shares"
    par_value: Decimal
    authorised_value: Optional[Decimal]
    issued_value: Optional[Decimal]
    authorised_shares: Optional[Decimal]
    issued_shares: Optional[Decimal]
    source: SourceRef                # the issued-capital cell

    def as_schedule_entry(self, member: str) -> dict:
        """Shape the note into a share_capital_classes schedule entry."""
        return {
            "member": member,
            "share_capital": self.issued_value,
            "value_shares_authorised": self.authorised_value,
            "shares_authorised": self.authorised_shares,
            "value_shares_issued": self.issued_value,
            "shares_issued": self.issued_shares,
            "value_shares_subscribed_fully_paid": self.issued_value,
            "shares_subscribed_fully_paid": self.issued_shares,
            "par_value_per_share": self.par_value,
        }


def _find_title(ws, title_norm, start=1):
    """(row, col) of a note title cell — normalised text equal to title_norm
    in the first columns — at or below `start`, else (None, None)."""
    for r in range(start, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == title_norm:
                return r, c
    return None, None


def _row_text(ws, r, c0, width=4):
    """(raw, normalised) label of a note row: the first text cell from the
    note's title column rightwards — note layouts often indent line labels
    one or two columns in from the title (HPL)."""
    for c in range(c0, c0 + width):
        v = ws.cell(r, c).value
        if isinstance(v, str) and v.strip() and not re.fullmatch(r"\(?[a-z0-9ivx]{1,4}[).]", v.strip(), re.I):
            return v, normalize_label(v)
    return None, ""


def _note_value_columns(ws, start, span=4):
    """Current/previous-year columns for a note's sub-table, by the years in
    the few header rows under the note title (current year = max year) — or,
    failing that, in the nearest header rows ABOVE it (notes annexed under a
    statement share one 'Particulars / 31.03.2025' header, Skynet)."""
    body = range(start, min(start + 30, ws.max_row) + 1)

    def year_cols(r0, r1):
        """Columns dated in rows r0..r1-1 that ALSO carry figures in the note
        — a year inside a description ('(2023 : 10,000,000) Equity shares')
        doesn't make a text column a year column."""
        out = []
        for c in range(1, ws.max_column + 1):
            text = " ".join(str(ws.cell(r, c).value) for r in range(max(r0, 1), r1)
                            if ws.cell(r, c).value not in (None, ""))
            years = _YEAR.findall(text)
            if years and any(isinstance(ws.cell(r, c).value, (int, float))
                             and not isinstance(ws.cell(r, c).value, bool) for r in body):
                out.append((c, max(int(y) for y in years)))
        return out
    cols = year_cols(start, start + span)
    for up in range(1, 250):                  # up to the shared header
        if cols:
            break
        cols = year_cols(start - up - 1, start - up + 1)
    cols.sort(key=lambda x: x[1], reverse=True)
    cy = cols[0][0] if cols else None
    py = cols[1][0] if len(cols) > 1 else None
    return cy, py


def _value_near(ws, label_row, value_col, lookahead=3):
    """First numeric value in `value_col` on the label row or the next rows."""
    for r in range(label_row, label_row + lookahead + 1):
        v = parse_decimal(ws.cell(r, value_col).value)
        if v is not None:
            return v, SourceRef(document=None, sheet=ws.title,
                                cell=f"{get_column_letter(value_col)}{r}")
    return None, None


def _extract_from_sheet(ws, start=1) -> Optional[ShareCapitalNote]:
    note_row, note_col = _find_title(ws, "share capital", start)
    if note_row is None:
        return None

    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None

    authorised = issued = None
    auth_src = issued_src = None
    par = None
    for r in range(note_row, min(note_row + 30, ws.max_row) + 1):
        raw, text = _row_text(ws, r, note_col)
        if isinstance(raw, str) and par is None:
            m = _PAR.search(raw)
            if m:
                par = Decimal(m.group(1).replace(",", ""))
        if authorised is None and "authorised" in text:
            authorised, auth_src = _value_near(ws, r, cy_col)
        if issued is None and "issued" in text and ("subscribed" in text or "paid" in text):
            issued, issued_src = _value_near(ws, r, cy_col)
    if issued is None and authorised is None:
        return None

    par = par or Decimal(10)         # equity par defaults to Rs.10 if unstated
    return ShareCapitalNote(
        class_label="Equity shares", par_value=par,
        authorised_value=authorised, issued_value=issued,
        authorised_shares=(authorised / par) if authorised else None,
        issued_shares=(issued / par) if issued else None,
        source=issued_src or auth_src)


def extract_share_capital(xlsx_path: str, statement_sheets=()) -> Optional[ShareCapitalNote]:
    """Find and read the share-capital note from any sheet of the workbook."""
    return _scan(xlsx_path, _extract_from_sheet, statement_sheets)


# ---------------------------------------------------------------- reserves
@dataclass
class ReservesNote:
    component_label: str             # e.g. "Surplus in the Statement of Profit and Loss"
    opening: Optional[Decimal]
    profit: Optional[Decimal]
    closing: Optional[Decimal]
    source: SourceRef

    @property
    def changes(self):
        if self.closing is None or self.opening is None:
            return None
        return self.closing - self.opening

    def as_schedule_entry(self, member: str) -> dict:
        return {
            "member": member,
            "reserves_closing": self.closing,
            "profit": self.profit,
            "additions": self.profit,            # additions to surplus = profit
            "changes": self.changes,
            "other_additions": 0, "other_appropriations": 0,
            "transfer_general_reserve": 0, "appropriations_dividend": 0,
            "appropriation_bonus": 0,
        }


def _extract_reserves_from_sheet(ws, start=1) -> Optional[ReservesNote]:
    note_row, note_col = _find_title(ws, "reserves and surplus", start)
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None

    component = opening = profit = closing = None
    src = None
    for r in range(note_row, min(note_row + 15, ws.max_row) + 1):
        raw, text = _row_text(ws, r, note_col)
        if component is None and r > note_row and "surplus" in text \
                and text != "reserves and surplus":
            component = raw
        if opening is None and "opening" in text:
            opening, _ = _value_near(ws, r, cy_col, lookahead=1)
        if profit is None and "profit" in text and "year" in text:
            profit, _ = _value_near(ws, r, cy_col, lookahead=1)
        if closing is None and text == "total":
            closing, src = _value_near(ws, r, cy_col, lookahead=1)
    if closing is None and profit is None:
        return None
    return ReservesNote(
        component_label=component or "Surplus in the Statement of Profit and Loss",
        opening=opening, profit=profit, closing=closing, source=src)


def extract_reserves(xlsx_path: str, statement_sheets=()) -> Optional[ReservesNote]:
    """Find and read the reserves-and-surplus note from any sheet."""
    return _scan(xlsx_path, _extract_reserves_from_sheet, statement_sheets)


# ---------------------------------------------------------------- inventories
@dataclass
class InventoriesNote:
    component_label: str             # e.g. "Closing stock"
    value: Optional[Decimal]
    source: SourceRef

    def as_schedule_entry(self, member: str) -> dict:
        return {"member": member, "inventories": self.value}


def _extract_inventories_from_sheet(ws, start=1) -> Optional[InventoriesNote]:
    note_row, note_col = _find_title(ws, "inventories", start)
    if note_row is None:
        return None
    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None

    component = value = src = None
    for r in range(note_row + 1, min(note_row + 12, ws.max_row) + 1):
        raw, text = _row_text(ws, r, note_col)
        if text in ("", "particulars", "inventories", "total"):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v:                             # first stock component carrying stock
            component, value, src = raw, v, s
            break
    if value is None:
        return None
    return InventoriesNote(component_label=component or "Closing stock",
                           value=value, source=src)


def extract_inventories(xlsx_path: str, statement_sheets=()) -> Optional[InventoriesNote]:
    """Find and read the inventories note from any sheet."""
    return _scan(xlsx_path, _extract_inventories_from_sheet, statement_sheets)


# ---------------------------------------------------------------- PPE schedule
@dataclass
class PPEAssetClass:
    label: str                       # e.g. "Plant & Machinery"
    gross_closing: Decimal
    accumulated_closing: Decimal
    source: SourceRef                # the gross-closing cell
    # movement (optional — only when the schedule exposes the columns)
    gross_opening: Optional[Decimal] = None
    additions: Optional[Decimal] = None
    disposals: Optional[Decimal] = None
    accumulated_opening: Optional[Decimal] = None
    depreciation: Optional[Decimal] = None


def _ppe_columns(ws, header_top, header_bot):
    """Locate the columns of the PPE movement grid by their header phrases
    (concatenated across the banded header rows). Returns a dict of column
    indices; gross-closing and accumulated-closing are required, the rest of
    the movement (opening / additions / disposals / depreciation) is optional."""
    cols = {}
    phrases = [("gross_close", "balances as on 31"), ("gross_open", "balances as on 01"),
               ("additions", "additions during"), ("disposals", "deletions during"),
               ("acc_close", "upto 31"), ("acc_open", "upto 01"),
               ("depreciation", "for the y")]
    for c in range(1, ws.max_column + 1):
        text = normalize_label(" ".join(
            str(ws.cell(r, c).value) for r in range(header_top, header_bot + 1)
            if ws.cell(r, c).value not in (None, "")))
        for key, phrase in phrases:
            if key not in cols and phrase in text:
                cols[key] = c
    return cols


def extract_ppe_schedule(xlsx_path: str) -> list:
    """Asset-class rows of the PPE/fixed-assets movement note: closing gross
    block and closing accumulated depreciation per class, with source cells.
    Net is derived (gross - accumulated) at generation so it ties at '000."""
    import os
    from extraction.excel import _SECTION_ALIASES
    primary = {normalize_label(a) for al in _SECTION_ALIASES.values() for a in al}
    wb = open_book(xlsx_path)
    try:
        for ws in wb.worksheets:
            if normalize_label(ws.title) in primary:
                continue
            # header band: the row with 'Particulars', through ~4 rows
            hr = None
            for r in range(1, min(15, ws.max_row) + 1):
                for c in range(1, min(ws.max_column, 4) + 1):
                    v = ws.cell(r, c).value
                    if isinstance(v, str) and normalize_label(v) == "particulars":
                        hr = r
                        break
                if hr:
                    break
            if hr is None:
                continue
            cols = _ppe_columns(ws, hr, hr + 4)
            label_col = next((c for c in range(1, 5)
                              if normalize_label(
                                  ws.cell(hr, c).value if isinstance(ws.cell(hr, c).value, str) else "")
                              == "particulars"), None)
            if not (cols.get("gross_close") and cols.get("acc_close") and label_col):
                continue
            rows = []
            for r in range(hr + 1, min(hr + 40, ws.max_row) + 1):
                raw = ws.cell(r, label_col).value
                text = normalize_label(raw if isinstance(raw, str) else "")
                if text == "total":
                    break
                if not text or text in ("particulars", "rs"):
                    continue
                def _col(key):
                    c = cols.get(key)
                    return parse_decimal(ws.cell(r, c).value) if c else None
                gross = _col("gross_close")
                if gross is None:
                    continue
                rows.append(PPEAssetClass(
                    label=raw.strip(), gross_closing=gross,
                    accumulated_closing=_col("acc_close") or Decimal(0),
                    gross_opening=_col("gross_open"), additions=_col("additions"),
                    disposals=_col("disposals"),
                    accumulated_opening=_col("acc_open"),
                    depreciation=_col("depreciation"),
                    source=SourceRef(os.path.basename(xlsx_path), ws.title,
                                     f"{get_column_letter(cols['gross_close'])}{r}")))
            if rows:
                return rows
    finally:
        wb.close()
    return []


# ---------------------------------------------------------------- generic note lines
@dataclass
class NoteLine:
    """One value-bearing line of a note (label + figure + source), for notes
    whose dimensional classification the CS confirms (borrowings, payables…).
    py_value carries the prior-year figure when the note exposes a PY column
    (used by the footnote tie-out); existing callers read label/value only."""
    label: str
    value: Decimal
    source: SourceRef
    py_value: Optional[Decimal] = None


def _extract_lines_from_sheet(ws, note_title_norm):
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            v = ws.cell(r, c).value
            if isinstance(v, str) and normalize_label(v) == note_title_norm:
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None
    cy_col, py_col = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None
    lines = []
    for r in range(note_row + 1, min(note_row + 40, ws.max_row) + 1):
        raw = ws.cell(r, note_col).value
        text = normalize_label(raw if isinstance(raw, str) else "")
        if text == "total":
            break                          # note ends at its total
        if text in ("", "particulars", note_title_norm):
            continue
        v, s = _value_near(ws, r, cy_col, lookahead=0)
        if v is not None and isinstance(raw, str):
            pv = _value_near(ws, r, py_col, lookahead=0)[0] if py_col else None
            lines.append(NoteLine(label=raw.strip(), value=v, source=s, py_value=pv))
    return lines or None


def extract_note_lines(xlsx_path: str, note_title: str) -> list:
    """Value-bearing lines of a named note (e.g. 'Long-term borrowings'),
    each label + figure + source cell. The CS classifies each onto the note's
    dimension axes; the figure is deterministic, the classification is judgment."""
    import os
    from extraction.excel import _SECTION_ALIASES
    primary = {normalize_label(a) for al in _SECTION_ALIASES.values() for a in al}
    nt = normalize_label(note_title)
    wb = open_book(xlsx_path)
    try:
        for ws in wb.worksheets:
            if normalize_label(ws.title) in primary:
                continue
            lines = _extract_lines_from_sheet(ws, nt)
            if lines:
                doc = os.path.basename(xlsx_path)
                return [NoteLine(l.label, l.value,
                                 SourceRef(doc, l.source.sheet, l.source.cell),
                                 py_value=l.py_value)
                        for l in lines]
    finally:
        wb.close()
    return []


# ---------------------------------------------------------------- shared
def _below_statement(ws) -> int:
    """First row after the statement on a statement sheet."""
    from extraction.excel import _find_header_row, _statement_end
    hr, _ = _find_header_row(ws)
    return (_statement_end(ws, hr) + 1) if hr else ws.max_row + 1


def _scan(xlsx_path, extractor, statement_sheets=()):
    """Run a per-sheet extractor over the workbook; return the first hit with
    its source stamped with the document name. Statement sheets are only
    searched BELOW their statement (notes annexed under it, as Skynet does)
    and only the ones chosen for this filing (statement_sheets) — never an
    older-year copy ('Balance Sheet In Lakh'); their line items would
    otherwise shadow the note tables."""
    import os
    from extraction.excel import _SECTION_ALIASES, _section_for_sheet
    primary = {normalize_label(a) for aliases in _SECTION_ALIASES.values()
               for a in aliases}
    wb = open_book(xlsx_path)
    try:
        for ws in wb.worksheets:
            start = 1
            title = normalize_label(ws.title)
            statement = (title in primary or ws.title in statement_sheets or (
                _section_for_sheet(ws.title) and not {"note", "notes"} & set(title.split())))
            if statement:
                if ws.title not in statement_sheets:
                    continue                    # not this filing's statement sheet
                start = _below_statement(ws)
            note = extractor(ws, start)
            if note is not None:
                if note.source:
                    note.source = SourceRef(
                        document=os.path.basename(xlsx_path),
                        sheet=note.source.sheet, cell=note.source.cell)
                return note
    finally:
        wb.close()
    return None

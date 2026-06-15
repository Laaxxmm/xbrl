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

import openpyxl
from openpyxl.utils import get_column_letter

from extraction.model import SourceRef, parse_decimal
from matcher.normalize import normalize_label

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


def _note_value_columns(ws, start, span=4):
    """Current/previous-year columns for a note's sub-table, by the years in
    the few header rows under the note title (current year = max year)."""
    cols = []
    for c in range(1, ws.max_column + 1):
        text = " ".join(
            str(ws.cell(r, c).value) for r in range(start, start + span)
            if ws.cell(r, c).value not in (None, ""))
        years = _YEAR.findall(text)
        if years:
            cols.append((c, max(int(y) for y in years)))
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


def _extract_from_sheet(ws) -> Optional[ShareCapitalNote]:
    # locate the "share capital" note title
    note_row = note_col = None
    for r in range(1, ws.max_row + 1):
        for c in range(1, min(ws.max_column, 6) + 1):
            if normalize_label(ws.cell(r, c).value
                               if isinstance(ws.cell(r, c).value, str) else "") == "share capital":
                note_row, note_col = r, c
                break
        if note_row:
            break
    if note_row is None:
        return None

    cy_col, _ = _note_value_columns(ws, note_row)
    if cy_col is None:
        return None

    authorised = issued = None
    auth_src = issued_src = None
    par = None
    for r in range(note_row, min(note_row + 30, ws.max_row) + 1):
        text = normalize_label(ws.cell(r, note_col).value
                               if isinstance(ws.cell(r, note_col).value, str) else "")
        raw = ws.cell(r, note_col).value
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


def extract_share_capital(xlsx_path: str) -> Optional[ShareCapitalNote]:
    """Find and read the share-capital note from any sheet of the workbook."""
    import os
    wb = openpyxl.load_workbook(xlsx_path, data_only=True, read_only=True)
    try:
        for ws in wb.worksheets:
            note = _extract_from_sheet(ws)
            if note is not None:
                if note.source:
                    note.source = SourceRef(document=os.path.basename(xlsx_path),
                                            sheet=note.source.sheet,
                                            cell=note.source.cell)
                return note
    finally:
        wb.close()
    return None

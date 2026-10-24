"""
Neutral extraction model — what every extractor (Excel/PDF/DOCX) produces.

A LineItem is taxonomy-agnostic: a label as it reads in the accounts, the
current/previous-year figures as Decimals, and a SourceRef per figure so the
figure is re-locatable in the original document (Guardrail 6). Mapping a
LineItem to an XBRL element is the matcher's job (Phase 2), not extraction's.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import List, Optional

from matcher.normalize import normalize_label


def parse_decimal(v):
    """Deterministic numeric parse shared by all extractors. Returns a Decimal
    or None. Booleans and non-numeric text are not figures. Handles commas,
    whitespace, ₹/` symbols, and parentheses-negatives."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        if v != v:                       # NaN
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


@dataclass(frozen=True)
class SourceRef:
    """Where a figure came from, so the CS can verify against reality."""
    document: str            # file name
    sheet: Optional[str] = None
    cell: Optional[str] = None      # Excel cell, e.g. "E13"
    page: Optional[int] = None      # PDF page (1-based)


@dataclass
class LineItem:
    label: str                              # as it reads in the accounts
    section: str                            # BS | PL | CFS | NOTE | ...
    cy_value: Optional[Decimal] = None
    py_value: Optional[Decimal] = None
    cy_source: Optional[SourceRef] = None
    py_source: Optional[SourceRef] = None
    note_ref: Optional[str] = None
    row: Optional[int] = None
    side: Optional[str] = None              # BS: "liabilities" | "assets" (headings)
    heading: Optional[str] = None           # nearest printed heading above the row
                                            # (Schedule III sub-lines: "(ii) Others"
                                            # belongs to "(a) Trade payables")

    @property
    def norm_label(self) -> str:
        return normalize_label(self.label)

    def has_value(self) -> bool:
        return self.cy_value is not None or self.py_value is not None


@dataclass
class ExtractionResult:
    document: str
    line_items: List[LineItem] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def by_section(self, section: str) -> List[LineItem]:
        return [li for li in self.line_items if li.section == section]

    def find(self, section: str, label_substr: str) -> Optional[LineItem]:
        """First line item in a section whose normalized label contains the
        normalized substring. Returns the one with a value if several match."""
        needle = normalize_label(label_substr)
        matches = [li for li in self.line_items
                   if li.section == section and needle in li.norm_label]
        if not matches:
            return None
        return next((li for li in matches if li.has_value()), matches[0])

    def with_values(self) -> List[LineItem]:
        return [li for li in self.line_items if li.has_value()]

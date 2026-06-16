"""
Neutral fact + unit models for the engine.

A Fact is taxonomy-agnostic at construction (element local name + context id +
value); its namespace, period type, and numeric/text nature are resolved
against taxonomy.db at emission time (engine/instance.py), never guessed here.

Unit/decimals derivation (derive_unit) is for FORWARD generation — the
review screen / Phase 6 assign a unit from the element's data type. It is
NOT used to reconstruct an existing filing (Loop C preserves the filed
units), so a filer's element-specific unit quirk can't break the round-trip.
"""

from dataclasses import dataclass
from typing import Optional, Union, Tuple

# data type -> (unit id, decimals) for numeric concepts. Everything else is
# non-numeric (no unit, no decimals). The unit ids are the engine's standard
# ids; the diff compares by measure, so id casing is irrelevant downstream.
_NUMERIC_UNIT = {
    "monetaryItemType": ("INR", "0"),
    "sharesItemType": ("Shares", "INF"),
    "perShareItemType": ("INRPerShare", "INF"),
    "percentItemType": ("Pure", "INF"),
    "decimalItemType": ("Pure", "INF"),   # taxonomy default; some filers tag
                                          # specific ratio elements as INR
    "pureItemType": ("Pure", "INF"),
}


@dataclass
class Unit:
    """An XBRL unit: a simple measure, or a divide (per-share)."""
    id: str
    measure: Optional[str] = None              # e.g. "iso4217:INR"
    numerator: Optional[str] = None
    denominator: Optional[str] = None

    def is_compound(self) -> bool:
        return self.numerator is not None and self.denominator is not None


def standard_units():
    """The four units a C&I filing needs."""
    return [
        Unit("INR", measure="iso4217:INR"),
        Unit("Shares", measure="xbrli:shares"),
        Unit("Pure", measure="xbrli:pure"),
        Unit("INRPerShare", numerator="iso4217:INR", denominator="xbrli:shares"),
    ]


def derive_unit(data_type: str) -> Tuple[Optional[str], Optional[str]]:
    """(unit_id, decimals) for a numeric data type, else (None, None)."""
    return _NUMERIC_UNIT.get(data_type, (None, None))


def is_numeric(data_type: str) -> bool:
    return data_type in _NUMERIC_UNIT


@dataclass
class Fact:
    element: str                               # local name (the tag)
    context_id: str
    value: Union[str, int, float, bool, None] = None
    unit_id: Optional[str] = None
    decimals: Optional[Union[int, str]] = None
    is_nil: bool = False

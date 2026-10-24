"""
Per-filing rounding level — what `LevelOfRoundingUsedInFinancialStatements`
declares and what every monetary fact is actually rounded to.

The level is a property of the FILING (the CS picks it on the company-details
screen; HPL, for example, has always filed actual rupees while Syeds files
thousands). The engine used to hardcode Thousands, which filed HPL's rupees as
'000. `rounding_level()` sets it for one generation call; `round_monetary()`
and `decimals_for()` read it.

The `decimals` attribute follows what the MCA-accepted filings actually carry:
monetary facts at a scaled level use "-1" (Syeds' '000 filing), actual-rupee
filings use "2" (HPL's). Values round to the level's quantum.

A ContextVar (not a module global) keeps concurrent requests apart: each
request's generation sees only its own level, and the default is Thousands so
anything that doesn't set it behaves exactly as before.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, ROUND_HALF_UP

DEFAULT_LEVEL = "Thousands"

# level -> unit (rupee divisor), XBRL "decimals", rounding quantum
LEVELS = {
    "Actual":    {"unit": 1, "decimals": "2", "quantum": Decimal("0.01")},
    "Thousands": {"unit": 1_000, "decimals": "-1", "quantum": Decimal(1_000)},
    "Lakhs":     {"unit": 100_000, "decimals": "-1", "quantum": Decimal(100_000)},
    "Millions":  {"unit": 1_000_000, "decimals": "-1", "quantum": Decimal(1_000_000)},
    "Crores":    {"unit": 10_000_000, "decimals": "-1", "quantum": Decimal(10_000_000)},
    "Billions":  {"unit": 1_000_000_000, "decimals": "-1",
                  "quantum": Decimal(1_000_000_000)},
}

_current = ContextVar("xbrl_rounding_level", default=DEFAULT_LEVEL)


def is_valid_level(level) -> bool:
    return level in LEVELS


def _spec(level: str) -> dict:
    try:
        return LEVELS[level]
    except KeyError:
        raise LookupError(f"unknown rounding level {level!r}; "
                          f"expected one of {sorted(LEVELS)}") from None


def level_unit(level: str) -> int:
    return _spec(level)["unit"]


def level_decimals(level: str) -> str:
    return _spec(level)["decimals"]


def level_quantum(level: str) -> Decimal:
    return _spec(level)["quantum"]


def current_level() -> str:
    return _current.get()


def current_unit() -> int:
    return level_unit(current_level())


def current_decimals() -> str:
    return level_decimals(current_level())


def current_quantum() -> Decimal:
    return level_quantum(current_level())


@contextmanager
def rounding_level(level: str):
    """Run a block at `level` (restores the previous level on exit)."""
    _spec(level)
    token = _current.set(level)
    try:
        yield level
    finally:
        _current.reset(token)


def round_monetary(value, unit: int = None):
    """Round an amount to the filing's precision. Scaled levels return an int
    (e.g. 41,014,809.59 -> 41,015,000 at '000); Actual returns a Decimal kept
    to the paisa (the way HPL files)."""
    if value is None or value == "":
        return value
    d = Decimal(str(value))
    if unit is None:
        unit = current_unit()
    if unit == 1:
        return d.quantize(Decimal("0.01"), ROUND_HALF_UP)
    return int((d / unit).quantize(Decimal(1), ROUND_HALF_UP)) * unit

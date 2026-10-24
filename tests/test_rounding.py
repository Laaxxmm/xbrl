"""Per-filing rounding level (engine/rounding.py) — the declaration, the value
rounding and the XBRL decimals must all follow the level the filing chooses."""

from decimal import Decimal

import pytest

from engine.facts import derive_unit
from engine.profile import company_facts
from engine.rounding import (DEFAULT_LEVEL, LEVELS, current_level, level_decimals,
                             level_quantum, level_unit, round_monetary,
                             rounding_level)


def test_default_level_is_thousands_so_old_behaviour_is_unchanged():
    assert DEFAULT_LEVEL == "Thousands"
    assert current_level() == "Thousands"
    assert derive_unit("monetaryItemType") == ("INR", "-1")


@pytest.mark.parametrize("level,unit,decimals", [
    ("Actual", 1, "2"),
    ("Thousands", 1_000, "-1"),
    ("Lakhs", 100_000, "-1"),
    ("Millions", 1_000_000, "-1"),
    ("Crores", 10_000_000, "-1"),
    ("Billions", 1_000_000_000, "-1"),
])
def test_every_taxonomy_rounding_level_is_supported(level, unit, decimals):
    assert level_unit(level) == unit
    assert level_decimals(level) == decimals
    with rounding_level(level):
        assert current_level() == level
        assert derive_unit("monetaryItemType") == ("INR", decimals)


def test_scaled_levels_round_to_the_level_and_actual_keeps_paise():
    with rounding_level("Thousands"):
        assert round_monetary(Decimal("41014809.59")) == 41_015_000
    with rounding_level("Lakhs"):
        assert round_monetary(Decimal("41014809.59")) == 41_000_000
    with rounding_level("Actual"):
        assert round_monetary(Decimal("41014809.59")) == Decimal("41014809.59")


def test_rounding_level_restores_the_previous_level():
    with rounding_level("Actual"):
        assert current_level() == "Actual"
    assert current_level() == "Thousands"


def test_unknown_level_fails_closed():
    with pytest.raises(LookupError):
        with rounding_level("Rupees-ish"):
            pass


def test_company_facts_declare_the_chosen_level(db):
    for level in LEVELS:
        facts = company_facts({"level_of_rounding": level}, db)
        el = "LevelOfRoundingUsedInFinancialStatements"
        f = next(f for f in facts if f.element == el)
        assert str(f.value) == level


def test_company_facts_default_to_thousands_when_unset(db):
    facts = company_facts({}, db)
    f = next(f for f in facts
             if f.element == "LevelOfRoundingUsedInFinancialStatements")
    assert str(f.value) == DEFAULT_LEVEL


def test_calc_tolerance_follows_the_declared_level():
    from validators.calculation import _rounding_half

    class FS:
        facts = []

    class F:
        def __init__(self, el, value):
            self.element, self.value, self.is_nil = el, value, False

    rules = {"rounding_element": "LevelOfRoundingUsedInFinancialStatements"}
    for level, half in [("Actual", Decimal("0.005")), ("Thousands", Decimal(500)),
                        ("Crores", Decimal(5_000_000))]:
        FS.facts = [F("LevelOfRoundingUsedInFinancialStatements", level)]
        assert _rounding_half(FS, rules) == half
    FS.facts = []
    assert _rounding_half(FS, rules) == Decimal(500)

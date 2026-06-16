"""Tests for engine.instance — fail-closed, DB-verified XBRL emission."""

from datetime import date

import pytest
from lxml import etree

from engine.instance import InstanceBuilder, EmissionError
from engine.facts import Fact, standard_units
from engine.contexts import Context, ExplicitDim, TypedDim
from tests.regression.diff_instances import fact_multiset

CIN = "U51909KA2021PTC153732"
I_CY = Context(id="I_CY", entity_cin=CIN, period=("instant", date(2025, 3, 31)))
D_CY = Context(id="D_CY", entity_cin=CIN,
               period=("duration", date(2024, 4, 1), date(2025, 3, 31)))


@pytest.fixture(scope="module")
def builder(db):
    return InstanceBuilder(db)


def _emit(builder, contexts, facts, units=None):
    return builder.build(CIN, contexts, units or standard_units(), facts)


# ---------------------------------------------------------------- happy path
def test_valid_facts_emit_and_reparse(builder, tmp_path):
    facts = [
        Fact("ShareCapital", "I_CY", value="1000000", unit_id="INR", decimals="0"),
        Fact("RevenueFromOperations", "D_CY", value="5000000", unit_id="INR", decimals="0"),
        Fact("NameOfCompany", "D_CY", value="Syeds Modern Rice Mills"),  # non-numeric, no unit
    ]
    p = tmp_path / "out.xml"
    builder.save(p, CIN, [I_CY, D_CY], standard_units(), facts)
    facts_emitted = fact_multiset(str(p))
    locals_ = {f.element[1] for f in facts_emitted}
    assert {"ShareCapital", "RevenueFromOperations", "NameOfCompany"} <= locals_


def test_nil_fact_emits_xsi_nil(builder):
    root = _emit(builder, [I_CY], [Fact("ShareCapital", "I_CY", is_nil=True)])
    el = root.find(".//{http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap}ShareCapital")
    assert el.get("{http://www.w3.org/2001/XMLSchema-instance}nil") == "true"
    assert el.text is None


# ---------------------------------------------------------------- fail closed
def test_unknown_element_raises(builder):
    with pytest.raises(EmissionError, match="not in taxonomy.db"):
        _emit(builder, [I_CY], [Fact("MadeUpElement", "I_CY", value="1", unit_id="INR")])


def test_period_mismatch_raises(builder):
    # RevenueFromOperations is a duration concept; placing it in an instant context
    with pytest.raises(EmissionError, match="period mismatch"):
        _emit(builder, [I_CY],
              [Fact("RevenueFromOperations", "I_CY", value="1", unit_id="INR")])


def test_numeric_without_unit_raises(builder):
    with pytest.raises(EmissionError, match="no unit"):
        _emit(builder, [I_CY], [Fact("ShareCapital", "I_CY", value="1")])


def test_non_numeric_with_unit_raises(builder):
    with pytest.raises(EmissionError, match="must not"):
        _emit(builder, [D_CY],
              [Fact("NameOfCompany", "D_CY", value="X", unit_id="INR")])


def test_undefined_context_raises(builder):
    with pytest.raises(EmissionError, match="undefined context"):
        _emit(builder, [I_CY],
              [Fact("ShareCapital", "MISSING", value="1", unit_id="INR")])


def test_undefined_unit_raises(builder):
    with pytest.raises(EmissionError, match="undefined unit"):
        _emit(builder, [I_CY],
              [Fact("ShareCapital", "I_CY", value="1", unit_id="NOPE")])


def test_bogus_dimension_member_raises(builder):
    ctx = Context(id="dim", entity_cin=CIN, period=("instant", date(2025, 3, 31)),
                  dims=(ExplicitDim("in-gaap:ClassesOfShareCapitalAxis",
                                    "in-gaap:NotARealMember"),))
    with pytest.raises(EmissionError, match="not in taxonomy.db"):
        _emit(builder, [ctx], [])


# ---------------------------------------------------------------- scenario, not segment
def test_dimensions_emitted_in_scenario_not_segment(builder):
    ctx = Context(id="dim", entity_cin=CIN, period=("instant", date(2025, 3, 31)),
                  dims=(ExplicitDim("in-gaap:ClassesOfShareCapitalAxis",
                                    "in-gaap:EquityShares1Member"),))
    facts = [Fact("ShareCapital", "dim", value="500", unit_id="INR", decimals="0")]
    xml = builder.to_bytes(CIN, [ctx], standard_units(), facts)
    assert b"scenario" in xml
    assert b"segment" not in xml
    assert b"explicitMember" in xml


def test_typed_dimension_emits_domain_value(builder):
    ctx = Context(id="rp", entity_cin=CIN,
                  period=("duration", date(2024, 4, 1), date(2025, 3, 31)),
                  dims=(TypedDim("in-gaap:CategoriesOfRelatedPartiesAxis",
                                 "in-gaap:RelatedPartiesDomain", "1"),))
    # a related-party text fact lives in this typed context
    facts = [Fact("NameOfRelatedParty", "rp", value="Holding Company Pvt Ltd")]
    root = builder.build(CIN, [ctx], standard_units(), facts)
    tm = root.find(".//{http://xbrl.org/2006/xbrldi}typedMember")
    assert tm is not None
    dom = tm.find("{http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap}RelatedPartiesDomain")
    assert dom is not None and dom.text == "1"

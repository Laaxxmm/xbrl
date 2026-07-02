"""Tests for engine.facts and engine.contexts.

The pivotal tests assert that DATA-DRIVEN context generation produces
signatures that actually occur in the golden filing — proving the
contexts.py refactor against MCA-accepted ground truth, not a fixture.
"""

import os
from datetime import date

import pytest
from lxml import etree

from engine.facts import derive_unit, is_numeric, standard_units, Unit
from engine.contexts import (
    ReportingPeriod, Context, ExplicitDim, generate_base_contexts,
    generate_explicit_dim_contexts, generate_typed_dim_contexts)
from tests.regression.diff_instances import _context_signatures

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")
CIN = "U51909KA2021PTC153732"

# Syed Modern's periods, read off the golden filing (dates, not taxonomy names)
RP = ReportingPeriod(
    cy_start=date(2024, 4, 1), cy_end=date(2025, 3, 31),
    py_start=date(2023, 4, 1), py_end=date(2024, 3, 31),
    ppy_end=date(2023, 3, 31))


@pytest.fixture(scope="module")
def golden_sigs():
    root = etree.parse(GOLDEN).getroot()
    return set(_context_signatures(root).values())


# ---------------------------------------------------------------- facts
# decimals mirror the MCA-accepted golden's tagging: monetary -1 ('000-rounded
# values must not assert rupee precision), counts/per-share/percent 2.
@pytest.mark.parametrize("dtype,unit,dec", [
    ("monetaryItemType", "INR", "-1"),
    ("sharesItemType", "Shares", "2"),
    ("perShareItemType", "INRPerShare", "2"),
    ("percentItemType", "Pure", "2"),
    ("pureItemType", "Pure", "2"),
])
def test_derive_unit_numeric(dtype, unit, dec):
    assert derive_unit(dtype) == (unit, dec)
    assert is_numeric(dtype)


@pytest.mark.parametrize("dtype", [
    "stringItemType", "textBlockItemType", "dateItemType", "booleanItemType",
    "CINNumber", "DINNumber"])
def test_derive_unit_non_numeric(dtype):
    assert derive_unit(dtype) == (None, None)
    assert not is_numeric(dtype)


def test_standard_units():
    units = {u.id: u for u in standard_units()}
    assert units["INR"].measure == "iso4217:INR"
    assert units["INRPerShare"].is_compound()
    assert units["Shares"].measure == "xbrli:shares"


# ---------------------------------------------------------------- base contexts
def test_base_context_signatures_match_golden(golden_sigs):
    """All 5 generated base-period signatures must occur in the filing."""
    for ctx in generate_base_contexts(RP, CIN):
        assert ctx.signature() in golden_sigs, \
            f"{ctx.id} signature {ctx.signature()} absent from golden"


def test_instant_vs_duration_signature_shape():
    icy = next(c for c in generate_base_contexts(RP, CIN) if c.id == "I_CY")
    dcy = next(c for c in generate_base_contexts(RP, CIN) if c.id == "D_CY")
    assert icy.signature()[0] == ("instant", "2025-03-31")
    assert dcy.signature()[0] == ("duration", "2024-04-01", "2025-03-31")


# ---------------------------------------------------------------- explicit dims
def test_explicit_dim_context_matches_golden(db, golden_sigs):
    """Generate share-capital-class contexts data-driven from the DB; the
    EquityShares1Member context at D_CY must exist in the golden filing."""
    ctxs = generate_explicit_dim_contexts(
        db, "in-gaap:ClassesOfShareCapitalAxis", "D_CY",
        ("duration", RP.cy_start, RP.cy_end), CIN)
    by_member = {c.dims[0].member: c for c in ctxs}
    assert "in-gaap:EquityShares1Member" in by_member
    assert by_member["in-gaap:EquityShares1Member"].signature() in golden_sigs


def test_explicit_member_must_exist_in_db(db):
    with pytest.raises(LookupError):
        generate_explicit_dim_contexts(
            db, "in-gaap:ClassesOfShareCapitalAxis", "D_CY",
            ("duration", RP.cy_start, RP.cy_end), CIN,
            members=["NotARealMember"])


# ---------------------------------------------------------------- typed dims
def test_typed_dim_context_matches_golden(db, golden_sigs):
    """Related-party typed context (value '1') at D_CY exists in the golden."""
    ctxs = generate_typed_dim_contexts(
        db, "in-gaap:CategoriesOfRelatedPartiesAxis", "D_CY",
        ("duration", RP.cy_start, RP.cy_end), CIN, values=["1"])
    assert ctxs[0].signature() in golden_sigs


def test_typed_axis_without_domain_raises(db):
    # an explicit (non-typed) axis has no typed_domain_ref
    with pytest.raises(LookupError):
        generate_typed_dim_contexts(
            db, "in-gaap:ClassesOfShareCapitalAxis", "D_CY",
            ("duration", RP.cy_start, RP.cy_end), CIN, values=["1"])

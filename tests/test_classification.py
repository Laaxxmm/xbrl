"""
Dimensional-classification layer (Stage 1, backend): extract a note's lines,
propose axis members, and generate multi-axis facts from a confirmed
classification — for notes whose member mapping is CS judgment (borrowings).
"""

import os
from decimal import Decimal

import pytest
from lxml import etree

from extraction.notes import extract_note_lines
from matcher.members import propose_members, axis_member_options
from engine.profile import classified_facts
from app.services import reporting_period_from_fy
from tests.regression.diff_instances import _context_signatures

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CIN = "U51909KA2021PTC153732"
FY = "2024-25"
XLSX = os.path.join(REPO_ROOT, "data", "clients", CIN, "filings", FY,
                    "source", "Syeds Modern rice mill Final FS FY 24-25 V7.xlsx")
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")

TIME_AXIS = "in-gaap:ClassificationBasedOnTimePeriodAxis"
CLASS_AXIS = "in-gaap:ClassificationOfBorrowingsAxis"
SUB_AXIS = "in-gaap:SubclassificationOfBorrowingsAxis"


def test_extract_borrowings_note_lines():
    lines = extract_note_lines(XLSX, "Long-term borrowings")
    by_label = {l.label: l for l in lines}
    director = next(l for l in lines if "director" in l.label.lower())
    assert director.value == Decimal("46856831")
    assert director.source.sheet == "Note BS-Liab" and director.source.cell == "G121"
    assert all("total" not in l.label.lower() for l in lines)   # total excluded
    assert len(lines) >= 4


def test_propose_members_surfaces_the_right_member(db):
    proposals = propose_members(db, CLASS_AXIS, "a) Loan from Directors", limit=6)
    members = {p["member"] for p in proposals}
    assert "in-gaap:LoansAndAdvancesFromDirectorsMember" in members
    # every proposed member is a real axis member with a label
    for p in proposals:
        assert db.element(p["member"].split(":")[-1]) is not None
        assert p["label"]


def test_axis_member_options_is_the_full_constrained_list(db):
    opts = axis_member_options(db, SUB_AXIS)
    members = {o["member"] for o in opts}
    assert {"in-gaap:SecuredBorrowingsMember",
            "in-gaap:UnsecuredBorrowingsMember"} <= members


def test_classified_fact_matches_golden(db):
    """A confirmed (Long-term / From Directors / Unsecured) classification
    produces the Borrowings fact under the 3-axis context that the golden
    files, with the value rounded to '000."""
    lines = extract_note_lines(XLSX, "Long-term borrowings")
    director = next(l for l in lines if "director" in l.label.lower())
    classification = [{
        "element": "Borrowings", "value": director.value,
        "members": {
            TIME_AXIS: "in-gaap:LongTermMember",
            CLASS_AXIS: "in-gaap:LoansAndAdvancesFromDirectorsMember",
            SUB_AXIS: "in-gaap:UnsecuredBorrowingsMember"}}]
    rp = reporting_period_from_fy(FY)
    contexts, facts = classified_facts(classification, db, rp, CIN)
    assert facts[0].element == "Borrowings"
    assert facts[0].value == "46857000"                 # 46856831 -> '000
    # the 3-axis context occurs in the golden filing
    golden_sigs = set(_context_signatures(etree.parse(GOLDEN).getroot()).values())
    assert contexts[0].signature() in golden_sigs
    assert len(contexts[0].dims) == 3

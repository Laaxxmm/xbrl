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
from matcher.memory import ClientMemory
from app.services import (reporting_period_from_fy, classify_lines,
                          generate_from_confirmed)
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


def test_propose_members_ranks_the_right_member_first(db):
    proposals = propose_members(db, CLASS_AXIS, "a) Loan from Directors", limit=6)
    # tuned scoring puts the loan-from-directors member ABOVE deposits-from-directors
    assert proposals[0]["member"] == "in-gaap:LoansAndAdvancesFromDirectorsMember"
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


# ---- Stage 2: persistence + UI data + end-to-end generation ---------------
DIRECTOR_MEMBERS = {
    TIME_AXIS: "in-gaap:LongTermMember",
    CLASS_AXIS: "in-gaap:LoansAndAdvancesFromDirectorsMember",
    SUB_AXIS: "in-gaap:UnsecuredBorrowingsMember",
}


def test_memory_stores_classification(db, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm_classification("a) Loan from Directors", "Borrowings",
                               DIRECTOR_MEMBERS, confirmed_by="laxman")
    # persisted and reloadable
    mem2 = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    rec = mem2.classification_lookup("a) Loan from Directors")
    assert rec["element"] == "Borrowings"
    assert rec["members"][CLASS_AXIS] == "in-gaap:LoansAndAdvancesFromDirectorsMember"
    assert any(e["action"] == "classify" for e in mem2.audit_log)


def test_memory_classification_fails_closed_on_bad_member(db, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    with pytest.raises(LookupError):
        mem.confirm_classification("x", "Borrowings",
                                   {CLASS_AXIS: "in-gaap:NotARealMember"})


def test_classify_lines_for_ui(db, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    notes = classify_lines(XLSX, db, mem)
    borrow = next(n for n in notes if n["id"] == "borrowings")
    assert borrow["rows"]
    row = borrow["rows"][0]
    assert {"label", "value", "source", "element", "axes"} <= set(row)
    assert len(row["axes"]) == 3
    for ax in row["axes"]:
        assert ax["options"] and ax["selected"]            # constrained + a default


def test_confirmed_classification_emits_fact_in_generation(db, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm_classification("a) Loan from Directors", "Borrowings",
                               DIRECTOR_MEMBERS, confirmed_by="laxman")
    out = generate_from_confirmed(XLSX, FY, CIN, mem, db)
    root = etree.fromstring(out["xml"])
    INGAAP = "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap"
    found = False
    for el in root.iter(f"{{{INGAAP}}}Borrowings"):
        if el.text == "46857000":
            found = True
    assert found, "confirmed borrowings classification not emitted"

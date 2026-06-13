"""Tests for matcher.retrieve — constrained candidate retrieval.

Element names asserted here are real taxonomy concepts (resolved via the db
fixture), per CLAUDE.md rule 2.
"""

import pytest

from matcher.retrieve import Retriever, Candidate


@pytest.fixture(scope="module")
def retriever(db):
    return Retriever.from_db(db)


# core CS-language labels: expected element must appear in the candidate list
CORE = [
    ("Revenue from operations", "RevenueFromOperations"),
    ("Trade receivables", "TradeReceivables"),
    ("Share capital", "ShareCapital"),
    ("Inventories", "Inventories"),
    ("Finance costs", "FinanceCosts"),
    ("Employee benefit expense", "EmployeeBenefitExpense"),
    ("Cost of materials consumed", "CostOfMaterialsConsumed"),
    ("Profit before tax", "ProfitBeforeTax"),
]


@pytest.mark.parametrize("label,expected", CORE, ids=[c[0] for c in CORE])
def test_core_labels_retrieve_top5(retriever, label, expected):
    cands = retriever.retrieve(label, limit=15)
    names = [c.element for c in cands]
    assert expected in names[:5], f"{expected} not in top-5 for {label!r}: {names[:5]}"


# Indian-terminology / acronym labels rely on the synonym table
SYNONYM_CASES = [
    ("Sundry Debtors", "TradeReceivables"),
    ("Sundry Creditors", "TradePayables"),
    ("PAT", "ProfitLossForPeriod"),
    ("Net block", "TangibleAssets"),
    ("Staff cost", "EmployeeBenefitExpense"),
]


@pytest.mark.parametrize("label,expected", SYNONYM_CASES, ids=[c[0] for c in SYNONYM_CASES])
def test_synonym_labels_rank_top1(retriever, label, expected):
    cands = retriever.retrieve(label, limit=15)
    assert cands, f"no candidates for {label!r}"
    assert cands[0].element == expected, \
        f"{label!r} top-1 was {cands[0].element}, expected {expected}"
    assert "synonym" in cands[0].source


def test_candidates_are_clean_and_real(retriever, db):
    for c in retriever.retrieve("trade receivables", limit=10):
        assert " " not in c.element, f"dirty element name: {c.element!r}"
        assert c.qname.endswith(":" + c.element)
        assert db.element(c.element) is not None
        assert c.namespace


def test_no_abstract_candidates(retriever, db):
    # query a term that hits many abstract headers
    for label in ["assets", "liabilities", "revenue", "expenses"]:
        for c in retriever.retrieve(label, limit=20):
            row = db.element(c.element)
            assert not row["abstract"], f"abstract {c.element} surfaced for {label!r}"


def test_monetary_only_filter(retriever):
    cands = retriever.retrieve("share capital", limit=20, monetary_only=True)
    assert all(c.data_type == "monetaryItemType" for c in cands)
    assert cands  # share capital is monetary, should survive


def test_period_type_filter(retriever):
    # revenue is a duration concept; filtering to instant should drop it
    instant = retriever.retrieve("revenue from operations", limit=20,
                                 period_type="instant")
    assert all(c.period_type == "instant" for c in instant)
    duration = retriever.retrieve("revenue from operations", limit=20,
                                  period_type="duration")
    assert "RevenueFromOperations" in [c.element for c in duration]


def test_results_bounded_and_sorted(retriever):
    cands = retriever.retrieve("provisions", limit=7)
    assert len(cands) <= 7
    scores = [c.score for c in cands]
    assert scores == sorted(scores, reverse=True)


def test_garbage_label_no_crash(retriever):
    assert retriever.retrieve("") == []
    # nonsense tokens: may be empty or a few weak hits, must not raise
    out = retriever.retrieve("zzzqqq xkcd 999 ###")
    assert isinstance(out, list)


def test_fts_special_chars_no_crash(retriever):
    # FTS5 reserved characters in raw label must not break the MATCH query
    for label in ['profit / (loss)', 'a "quoted" term', "trade-receivables*",
                  "NEAR()", "a AND b OR c"]:
        out = retriever.retrieve(label)
        assert isinstance(out, list)


def test_works_without_synonyms(db):
    """Retriever must function on FTS alone (empty synonym table)."""
    from matcher.synonyms import SynonymTable
    r = Retriever(db, SynonymTable.empty())
    names = [c.element for c in r.retrieve("trade receivables", limit=10)]
    assert "TradeReceivables" in names

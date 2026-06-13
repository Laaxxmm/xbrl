"""Tests for matcher.confidence — computed green/amber/red (Guardrail 5)."""

import pytest

from matcher.confidence import compute_confidence, GREEN, AMBER, RED
from matcher.retrieve import Candidate


def cand(name, score, period="duration", bal="credit", source="fts"):
    return Candidate(element=name, qname=f"in-gaap:{name}", namespace="ns",
                     standard_label=name, data_type="monetaryItemType",
                     period_type=period, balance=bal, is_text_block=False,
                     score=score, source=source)


def conf(cands, idx=0, **kw):
    kw.setdefault("classify_status", "chosen")
    return compute_confidence(candidates=cands, chosen_index=idx, **kw)


def test_clear_winner_first_year_is_green():
    cands = [cand("RevenueFromOperations", 10.0), cand("OtherIncome", 2.0)]
    c = conf(cands)
    assert c.level == GREEN
    assert c.score >= 0.8


def test_lone_candidate_is_green():
    c = conf([cand("ShareCapital", 5.0, period="instant", bal="credit")])
    assert c.level == GREEN
    assert "only candidate" in c.reasons


def test_narrow_gap_is_amber():
    cands = [cand("RevenueFromOperations", 5.0), cand("RevenueFromSaleOfProducts", 4.9)]
    c = conf(cands)
    assert c.level == AMBER
    assert c.factors["gap_ok"] is False


def test_period_mismatch_is_red():
    # chosen is a duration element but the context is instant -> structural error
    cands = [cand("RevenueFromOperations", 10.0, period="duration"),
             cand("OtherIncome", 1.0)]
    c = conf(cands, expected_period_type="instant")
    assert c.level == RED
    assert any("period mismatch" in r for r in c.reasons)


def test_period_match_keeps_green():
    cands = [cand("ShareCapital", 10.0, period="instant"), cand("OtherIncome", 1.0)]
    c = conf(cands, expected_period_type="instant")
    assert c.level == GREEN


def test_balance_mismatch_is_amber():
    cands = [cand("TradeReceivables", 10.0, bal="debit"), cand("OtherIncome", 1.0)]
    c = conf(cands, expected_balance="credit")
    assert c.level == AMBER
    assert any("balance mismatch" in r for r in c.reasons)


def test_prior_year_disagreement_is_amber():
    cands = [cand("RevenueFromOperations", 10.0), cand("OtherIncome", 1.0)]
    c = conf(cands, prior_year_element="OtherIncome")
    assert c.level == AMBER
    assert c.factors["prior_ok"] is False


def test_prior_year_agreement_stays_green():
    cands = [cand("RevenueFromOperations", 10.0), cand("OtherIncome", 1.0)]
    c = conf(cands, prior_year_element="RevenueFromOperations")
    assert c.level == GREEN
    assert c.factors["prior_ok"] is True


def test_no_decision_is_red():
    for status in ("none", "parse_failed", "no_candidates"):
        c = compute_confidence(candidates=[cand("X", 1.0)], chosen_index=None,
                               classify_status=status)
        assert c.level == RED
        assert c.score < 0.2


def test_ambiguous_synonyms_are_amber():
    # two synonym-backed candidates clustered at the same lifted score
    cands = [cand("DepreciationDepletionAndAmortisationExpense", 1001.0,
                  source="synonym"),
             cand("AdjustmentForDepreciationAndAmortisation", 1000.5,
                  source="synonym")]
    c = conf(cands)
    assert c.level == AMBER          # human must disambiguate


def test_synonym_vs_fts_clear_gap_is_green():
    cands = [cand("TradeReceivables", 1000.0, source="synonym"),
             cand("OtherCurrentAssets", 3.0, source="fts")]
    c = conf(cands)
    assert c.level == GREEN


def test_rollup_inconsistency_degrades_to_amber():
    cands = [cand("RevenueFromOperations", 10.0), cand("OtherIncome", 1.0)]
    c = conf(cands, rollup_ok=False)
    assert c.level == AMBER


def test_score_ordering_green_amber_red():
    green = conf([cand("A", 10.0), cand("B", 1.0)]).score
    amber = conf([cand("A", 5.0), cand("B", 4.9)]).score
    red = compute_confidence(candidates=[cand("A", 1.0)], chosen_index=None,
                             classify_status="none").score
    assert green > amber > red


def test_gap_threshold_override():
    cands = [cand("A", 5.0), cand("B", 4.0)]   # gap_ratio = 0.2
    assert conf(cands, gap_threshold=0.15).level == GREEN
    assert conf(cands, gap_threshold=0.5).level == AMBER


def test_multiple_degraders_still_amber_not_crash():
    cands = [cand("A", 5.0, bal="debit"), cand("B", 4.9)]
    c = conf(cands, expected_balance="credit", prior_year_element="B")
    assert c.level == AMBER

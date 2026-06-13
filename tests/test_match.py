"""Tests for matcher.match — the orchestrator (memory -> retrieve -> classify
-> confidence)."""

import pytest

from matcher.match import Matcher
from matcher.classify import Classifier
from matcher.memory import ClientMemory
from matcher.confidence import GREEN, RED

CIN = "U51909KA2021PTC153732"


def top1():
    return Classifier(decide_fn=lambda p: '{"choice": 0}')


def exploding_classifier():
    def boom(prompt):
        raise AssertionError("classifier must not be called on a memory hit")
    return Classifier(decide_fn=boom)


def test_memory_hit_short_circuits_classifier(db, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    mem.confirm("Sundry Debtors", "TradeReceivables", confirmed_by="laxman")
    m = Matcher(db, classifier=exploding_classifier(), memory=mem)
    res = m.match("sundry debtors")          # normalization-insensitive hit
    assert res.source == "memory"
    assert res.element == "TradeReceivables"
    assert res.confidence.level == GREEN
    assert res.classify is None
    assert res.provenance["source"] == "memory"


def test_matcher_path_when_no_memory_hit(db):
    m = Matcher(db, classifier=top1())
    res = m.match("Trade receivables")
    assert res.source == "matcher"
    assert res.element is not None
    assert res.candidates
    assert res.classify is not None
    assert res.provenance["model"] == "claude-sonnet-4-6"
    assert "prompt_hash" in res.provenance
    assert res.provenance["classify_status"] == "chosen"


def test_no_candidates_is_red(db):
    m = Matcher(db, classifier=top1())
    res = m.match("")                         # nothing to retrieve
    assert res.element is None
    assert res.confidence.level == RED
    assert res.classify.status == "no_candidates"


def test_period_type_mismatch_surfaces_as_red(db):
    """Revenue is a duration concept; asking for it in an instant context is
    a structural error -> red (Guardrail 5)."""
    m = Matcher(db, classifier=top1())
    res = m.match("Revenue from operations", expected_period_type="instant")
    assert res.confidence.level == RED


def test_memory_takes_precedence_even_when_matcher_would_differ(db, tmp_path):
    mem = ClientMemory(CIN, clients_root=str(tmp_path), db=db)
    # confirm a deliberately unusual mapping; memory must win regardless
    mem.confirm("Revenue from operations", "OtherIncome", confirmed_by="laxman")
    m = Matcher(db, classifier=top1(), memory=mem)
    res = m.match("Revenue from operations")
    assert res.element == "OtherIncome"
    assert res.source == "memory"

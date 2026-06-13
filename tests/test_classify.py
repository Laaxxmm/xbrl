"""Tests for matcher.classify — constrained, index-only LLM classifier.

No API key or SDK needed: a decide_fn seam injects deterministic raw model
text. The central guardrail under test is that an element can ONLY come
from candidates[index] — never from model free text or an out-of-range index.
"""

import pytest

from matcher.classify import Classifier, ClassifyResult
from matcher.retrieve import Candidate


def make_candidates():
    def c(name, label, period="duration", bal="credit"):
        return Candidate(element=name, qname=f"in-gaap:{name}", namespace="ns",
                         standard_label=label, data_type="monetaryItemType",
                         period_type=period, balance=bal, is_text_block=False,
                         score=1.0, source="fts")
    return [
        c("RevenueFromOperations", "Revenue From Operations"),
        c("RevenueFromSaleOfProducts", "Revenue From Sale Of Products"),
        c("OtherIncome", "Other Income"),
    ]


def fixed(text):
    """decide_fn that always returns the same raw text."""
    return lambda prompt: text


def sequence(*texts):
    """decide_fn that returns each text in turn (then repeats the last)."""
    box = {"i": 0}
    def fn(prompt):
        i = min(box["i"], len(texts) - 1)
        box["i"] += 1
        return texts[i]
    return fn


def test_no_candidates():
    r = Classifier(decide_fn=fixed('{"choice": 0}')).classify("x", [])
    assert r.status == "no_candidates"
    assert r.element is None and r.index is None
    assert r.attempts == 0


def test_basic_choice_by_index():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": 0}')).classify(
        "Revenue from operations", cands)
    assert r.status == "chosen"
    assert r.index == 0
    assert r.element == "RevenueFromOperations"
    assert r.attempts == 1
    assert r.model == "claude-sonnet-4-6"
    assert len(r.prompt_hash) == 64


def test_explicit_decline():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": null}')).classify("mystery", cands)
    assert r.status == "none"
    assert r.element is None


def test_element_only_from_candidates_not_text():
    """Even if the model writes an element name, we use candidates[index]."""
    cands = make_candidates()
    r = Classifier(decide_fn=fixed(
        '{"choice": 2, "element": "TotallyMadeUpElement"}')).classify("x", cands)
    assert r.element == "OtherIncome"      # candidates[2], NOT the model's text
    assert r.index == 2


def test_out_of_range_index_never_selects():
    """A hallucinated/out-of-range index must fail closed, never pick."""
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": 99}')).classify("x", cands)
    assert r.status == "parse_failed"
    assert r.element is None
    assert r.attempts == 3                  # 1 + 2 retries, all rejected


def test_choice_by_name_is_invalid():
    """The model must choose by index; a string element name is rejected."""
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": "RevenueFromOperations"}')).classify(
        "x", cands)
    assert r.status == "parse_failed"
    assert r.element is None


def test_boolean_choice_rejected():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": true}')).classify("x", cands)
    assert r.status == "parse_failed"


def test_unparseable_fails_closed_after_retries():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed("I think it is revenue, definitely")).classify(
        "x", cands)
    assert r.status == "parse_failed"
    assert r.element is None
    assert r.attempts == 3


def test_recovers_on_retry():
    cands = make_candidates()
    fn = sequence("garbage no json", '{"choice": 1}')
    r = Classifier(decide_fn=fn).classify("x", cands)
    assert r.status == "chosen"
    assert r.index == 1
    assert r.element == "RevenueFromSaleOfProducts"
    assert r.attempts == 2


def test_tolerates_json_fences_and_prose():
    cands = make_candidates()
    raw = 'Sure!\n```json\n{"choice": 0}\n```\nHope that helps.'
    r = Classifier(decide_fn=fixed(raw)).classify("x", cands)
    assert r.status == "chosen" and r.index == 0


def test_retry_cap_respected():
    cands = make_candidates()
    calls = {"n": 0}
    def fn(prompt):
        calls["n"] += 1
        return "nope"
    Classifier(decide_fn=fn, max_retries=2).classify("x", cands)
    assert calls["n"] == 3                  # never exceeds 1 + max_retries


def test_prompt_hash_depends_on_inputs():
    cands = make_candidates()
    clf = Classifier(decide_fn=fixed('{"choice": 0}'))
    h1 = clf.classify("Revenue from operations", cands).prompt_hash
    h2 = clf.classify("Trade receivables", cands).prompt_hash
    assert h1 != h2                          # different label -> different prompt
    # stable for identical inputs
    h3 = clf.classify("Revenue from operations", cands).prompt_hash
    assert h1 == h3


def test_module_imports_without_anthropic_sdk():
    """Constructing a Classifier must not require the SDK or an API key."""
    clf = Classifier()        # no client, no decide_fn
    assert clf.model == "claude-sonnet-4-6"
    # parsing helpers work with no network
    assert Classifier._parse_choice('{"choice": 1}', 3) == (1, True)
    assert Classifier._parse_choice('{"choice": null}', 3) == (None, True)
    assert Classifier._parse_choice('{"choice": 5}', 3) == (None, False)

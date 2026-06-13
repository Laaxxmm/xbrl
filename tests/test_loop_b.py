"""
Loop B — matcher evaluation harness (HANDOFF Section 5).

Gold set: every concept actually filed in data/golden/ (the filed element
IS the right answer), paired with its taxonomy standard label.

Acceptance criteria asserted here:
  - retrieval top-5 recall >= 98%, top-1 >= 85% on the gold set;
  - ZERO wrong-greens.

The zero-wrong-greens criterion is proved offline, no API needed. By design
(matcher/confidence.py) green is awarded ONLY to the strict top-scored
candidate with a clear gap; a classifier that picks any lower candidate can
never reach green. Therefore the set of green outcomes under ANY classifier
is a subset of the green outcomes under a deterministic top-1 classifier, so
"top-1 classifier produces zero wrong-greens" UPPER-BOUNDS wrong-greens for
the real LLM too. We assert that bound here, and additionally exercise the
live LLM (top-1 accuracy) when ANTHROPIC_API_KEY is present.

The messy-label (legacy variant) evals measure real-world Indian
terminology. NOTE the synonym table is seeded from those same legacy
patterns, so the synonyms-ON variant number is partly in-sample — it is
reported as a wiring/improvement check, not a generalization metric. The
synonyms-OFF number is the honest FTS-only floor for unseen terminology.
"""

import os

import pytest

from matcher.retrieve import Retriever
from matcher.synonyms import SynonymTable, SYNONYMS_PATH
from matcher.classify import Classifier
from matcher.match import Matcher
from matcher.confidence import GREEN, AMBER, RED
from tests.build_gold_set import build_gold_set, variant_cases, GOLDEN_DIR

HAS_API = bool(os.environ.get("ANTHROPIC_API_KEY"))

TOP5_TARGET = 0.98
TOP1_TARGET = 0.85

# deterministic "always pick retrieval #1" classifier — no API
TOP1_CLASSIFIER = Classifier(decide_fn=lambda prompt: '{"choice": 0}')


@pytest.fixture(scope="module")
def gold(db):
    return build_gold_set(GOLDEN_DIR, db)


@pytest.fixture(scope="module")
def gold_pairs(gold):
    return [{"label": e["standard_label"], "element": e["element"]}
            for e in gold["elements"] if e["standard_label"]]


@pytest.fixture(scope="module")
def syn_retriever(db):
    return Retriever(db, SynonymTable.load(SYNONYMS_PATH, db))


@pytest.fixture(scope="module")
def fts_retriever(db):
    return Retriever(db, SynonymTable.empty())


def _recall(retriever, pairs):
    n = len(pairs)
    h1 = h5 = 0
    misses = []
    for p in pairs:
        names = [c.element for c in retriever.retrieve(p["label"], limit=5)]
        if p["element"] in names[:1]:
            h1 += 1
        if p["element"] in names[:5]:
            h5 += 1
        else:
            misses.append((p["label"], p["element"], names[:3]))
    return h1 / n, h5 / n, n, misses


def _green_audit(db, retriever, classifier, pairs):
    """Run the full matcher over (label->element) pairs; bucket by confidence
    and flag any green whose element != the gold element."""
    m = Matcher(db, retriever=retriever, classifier=classifier)
    levels = {GREEN: 0, AMBER: 0, RED: 0}
    wrong_greens, right_greens = [], 0
    for p in pairs:
        res = m.match(p["label"])
        levels[res.confidence.level] += 1
        if res.confidence.level == GREEN:
            if res.element == p["element"]:
                right_greens += 1
            else:
                wrong_greens.append((p["label"], p["element"], res.element))
    return levels, right_greens, wrong_greens


# ---------------------------------------------------------------- gold set
def test_gold_set_all_filed_concepts_resolve(gold):
    """Every concept in the MCA-accepted filing resolves in taxonomy.db —
    an end-to-end check of the Phase 1H indexer against a real instance."""
    assert gold["unresolved"] == [], gold["unresolved"]
    assert len(gold["elements"]) >= 300, len(gold["elements"])


# ---------------------------------------------------------------- recall
def test_standard_label_recall_meets_loop_b_targets(syn_retriever, gold_pairs):
    top1, top5, n, misses = _recall(syn_retriever, gold_pairs)
    assert top5 >= TOP5_TARGET, f"top5={top5:.3f} (<{TOP5_TARGET}); misses={misses[:5]}"
    assert top1 >= TOP1_TARGET, f"top1={top1:.3f} (<{TOP1_TARGET})"


# ---------------------------------------------------------------- safety
def test_zero_wrong_greens_upper_bound(db, syn_retriever, gold_pairs):
    """The deterministic top-1 classifier upper-bounds wrong-greens for any
    classifier (see module docstring). Must be exactly zero, and not by
    trivially marking everything amber."""
    levels, right_greens, wrong_greens = _green_audit(
        db, syn_retriever, TOP1_CLASSIFIER, gold_pairs)
    assert wrong_greens == [], f"{len(wrong_greens)} wrong-greens: {wrong_greens[:10]}"
    assert right_greens >= 100, f"only {right_greens} greens — calibration too timid"
    assert levels[GREEN] + levels[AMBER] + levels[RED] == len(gold_pairs)


# ---------------------------------------------------------------- synonyms
def test_synonyms_improve_messy_label_recall(syn_retriever, fts_retriever, db):
    cases = variant_cases(db, build_gold_set(GOLDEN_DIR, db)["elements"])
    assert cases, "no variant cases derived from legacy patterns"
    _, off5, _, _ = _recall(fts_retriever, cases)
    _, on5, _, _ = _recall(syn_retriever, cases)
    assert on5 > off5, f"synonyms did not help: off={off5:.3f} on={on5:.3f}"
    assert on5 >= 0.90, f"synonyms-on messy top5={on5:.3f} (<0.90)"


def test_fts_only_messy_recall_floor(fts_retriever, db):
    """Honest FTS-only floor for unseen Indian terminology (no synonyms).
    Regression guard; this is the number that improves as more golden
    filings seed more synonyms."""
    cases = variant_cases(db, build_gold_set(GOLDEN_DIR, db)["elements"])
    _, off5, _, _ = _recall(fts_retriever, cases)
    assert off5 >= 0.60, f"FTS-only messy top5 regressed to {off5:.3f}"


# ---------------------------------------------------------------- live LLM
@pytest.mark.skipif(not HAS_API, reason="ANTHROPIC_API_KEY not set")
def test_llm_classification_zero_wrong_greens_live(db, syn_retriever, gold_pairs):
    """When a key is available, exercise the real classifier over a bounded
    sample. Safety (zero wrong-greens) is already proved; this confirms the
    API path runs and the LLM maintains acceptable top-1 selection."""
    sample = gold_pairs[:40]
    live = Classifier()  # real Anthropic client, temperature 0
    levels, right_greens, wrong_greens = _green_audit(
        db, syn_retriever, live, sample)
    assert wrong_greens == [], f"LLM wrong-greens: {wrong_greens}"
    # top-1 accuracy over the sample (chosen element == gold)
    m = Matcher(db, retriever=syn_retriever, classifier=live)
    correct = sum(1 for p in sample if m.match(p["label"]).element == p["element"])
    assert correct / len(sample) >= TOP1_TARGET, \
        f"LLM top-1={correct/len(sample):.3f} over {len(sample)} sample"

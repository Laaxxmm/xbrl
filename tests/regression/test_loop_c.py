"""
Loop C — generate -> validate -> diff (HANDOFF Section 5).

Round-trips the MCA-accepted golden filing through the engine: parse it into
the engine's neutral Context/Unit/Fact objects, re-emit via the DB-verified
InstanceBuilder, and assert the regenerated instance diffs CLEAN against the
golden as a fact set.

This proves, against real ground truth:
  - the emission layer is faithful and lossless (every fact reproduced);
  - DB-verified emission accepts all 1,500+ filed facts with zero raises —
    i.e. every filed element/period/unit is consistent with taxonomy.db;
  - dimensions round-trip through xbrli:scenario;
  - the diff harness works on a real, large instance.

SCOPE BOUNDARY: contexts/dimensions/units here are reconstructed FROM the
golden, not generated from business inputs — full Excel/PDF -> facts
regeneration is Phase 4 (extraction). Data-driven context GENERATION is
proved separately in tests/test_engine_contexts.py (generated base/explicit/
typed context signatures occur in the golden).
"""

import copy
import os

import pytest
from lxml import etree

from engine.namespaces import NAMESPACES
from engine.instance import InstanceBuilder
from engine.load import parse_instance
from tests.regression.diff_instances import diff_instances, LINK

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")

XBRLI = NAMESPACES["xbrli"]


@pytest.fixture(scope="module")
def parsed():
    return parse_instance(GOLDEN)


def test_parse_extracts_expected_volumes(parsed):
    cin, contexts, units, facts, *_ = parsed
    assert cin == "U51909KA2021PTC153732"
    assert len(contexts) == 192
    assert len(facts) > 1500
    assert {u.id for u in units} >= {"INR", "Shares", "Pure", "INRPerShare"}


def test_loop_c_round_trip_diffs_clean(db, parsed, tmp_path):
    """THE Loop C acceptance: regenerate the golden through the engine and
    diff clean (fact-set, signature-based). DB-verified emission must accept
    every filed fact without raising."""
    cin, contexts, units, facts, *_ = parsed
    out = tmp_path / "regenerated.xml"
    InstanceBuilder(db).save(out, cin, contexts, units, facts)
    res = diff_instances(GOLDEN, str(out))
    assert res.clean, res.summary()
    assert res.count_a == res.count_b > 1500


def _count_footnotes(path):
    return len(etree.parse(str(path)).getroot().findall(f".//{{{LINK}}}footnote"))


def test_round_trip_preserves_all_footnotes(db, parsed, tmp_path):
    """The footnote linkbase (27 footnotes) survives the round-trip and the
    footnote-aware diff stays clean."""
    cin, contexts, units, facts, footnotes = parsed
    assert len(footnotes) == 27
    assert sum(1 for f in facts if f.footnote) == 27
    out = tmp_path / "regenerated.xml"
    InstanceBuilder(db).save(out, cin, contexts, units, facts)
    assert _count_footnotes(out) == 27
    assert diff_instances(GOLDEN, str(out)).clean


def test_diff_catches_dropped_footnote(db, parsed, tmp_path):
    """NEGATIVE: proves the harness now compares footnotes — drop one from the
    regenerated instance and the diff must go not-clean."""
    cin, contexts, units, facts, _ = parsed
    facts = copy.deepcopy(facts)
    next(f for f in facts if f.footnote).footnote = None   # drop one
    out = tmp_path / "missing_footnote.xml"
    InstanceBuilder(db).save(out, cin, contexts, units, facts)
    assert _count_footnotes(out) == 26
    res = diff_instances(GOLDEN, str(out))
    assert not res.clean
    assert sum(res.only_in_a.values()) >= 1                # golden footnote gone


def test_regenerated_instance_reparses(db, parsed, tmp_path):
    cin, contexts, units, facts, *_ = parsed
    out = tmp_path / "regenerated.xml"
    InstanceBuilder(db).save(out, cin, contexts, units, facts)
    root = etree.parse(str(out)).getroot()
    assert root.tag == f"{{{XBRLI}}}xbrl"
    # dimensions land in scenario, never segment
    assert root.find(f".//{{{XBRLI}}}scenario") is not None
    assert root.find(f".//{{{XBRLI}}}segment") is None

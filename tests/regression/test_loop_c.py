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

import os
from datetime import date

import pytest
from lxml import etree

from engine.namespaces import NAMESPACES
from engine.facts import Fact, Unit
from engine.contexts import Context, ExplicitDim, TypedDim
from engine.instance import InstanceBuilder
from tests.regression.diff_instances import diff_instances

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")

XBRLI = NAMESPACES["xbrli"]
XBRLDI = NAMESPACES["xbrldi"]
XSI = NAMESPACES["xsi"]
_URI_TO_PREFIX = {u: p for p, u in NAMESPACES.items()}


def _qname(text, nsmap):
    """Resolve a QName (or unprefixed name) against `nsmap`, then re-express
    it with the engine's own prefix for that namespace — so reconstructed
    QNames are independent of the filing's prefix choices."""
    text = (text or "").strip()
    if ":" in text:
        pfx, local = text.split(":", 1)
        uri = nsmap.get(pfx)
    else:
        uri, local = nsmap.get(None), text
    prefix = _URI_TO_PREFIX.get(uri)
    if prefix is None:
        raise KeyError(f"namespace {uri!r} (from {text!r}) not in engine config")
    return f"{prefix}:{local}"


def parse_instance(path):
    """Golden XML -> (cin, [Context], [Unit], [Fact]). Preserves periods,
    dimensions, units, and values as filed."""
    root = etree.parse(path).getroot()
    cin = root.find(f".//{{{XBRLI}}}identifier").text.strip()

    contexts = []
    for ctx in root.findall(f"{{{XBRLI}}}context"):
        period = ctx.find(f"{{{XBRLI}}}period")
        inst = period.find(f"{{{XBRLI}}}instant")
        if inst is not None:
            per = ("instant", date.fromisoformat(inst.text.strip()))
        else:
            per = ("duration",
                   date.fromisoformat(period.find(f"{{{XBRLI}}}startDate").text.strip()),
                   date.fromisoformat(period.find(f"{{{XBRLI}}}endDate").text.strip()))
        dims = []
        for em in ctx.iter(f"{{{XBRLDI}}}explicitMember"):
            dims.append(ExplicitDim(axis=_qname(em.get("dimension"), em.nsmap),
                                    member=_qname(em.text, em.nsmap)))
        for tm in ctx.iter(f"{{{XBRLDI}}}typedMember"):
            child = next(c for c in tm if isinstance(c.tag, str))
            q = etree.QName(child)
            domain = f"{_URI_TO_PREFIX[q.namespace]}:{q.localname}"
            dims.append(TypedDim(axis=_qname(tm.get("dimension"), tm.nsmap),
                                 domain=domain, value=(child.text or "").strip()))
        contexts.append(Context(id=ctx.get("id"), entity_cin=cin, period=per,
                                dims=tuple(dims)))

    units = []
    for u in root.findall(f"{{{XBRLI}}}unit"):
        div = u.find(f"{{{XBRLI}}}divide")
        if div is not None:
            units.append(Unit(
                id=u.get("id"),
                numerator=div.find(f"{{{XBRLI}}}unitNumerator/{{{XBRLI}}}measure").text.strip(),
                denominator=div.find(f"{{{XBRLI}}}unitDenominator/{{{XBRLI}}}measure").text.strip()))
        else:
            units.append(Unit(id=u.get("id"),
                              measure=u.find(f"{{{XBRLI}}}measure").text.strip()))

    facts = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        cref = el.get("contextRef")
        if cref is None:
            continue
        q = etree.QName(el)
        nil = el.get(f"{{{XSI}}}nil") == "true"
        facts.append(Fact(
            element=q.localname, context_id=cref,
            value=None if nil else el.text,
            unit_id=el.get("unitRef"), decimals=el.get("decimals"), is_nil=nil))
    return cin, contexts, units, facts


@pytest.fixture(scope="module")
def parsed():
    return parse_instance(GOLDEN)


def test_parse_extracts_expected_volumes(parsed):
    cin, contexts, units, facts = parsed
    assert cin == "U51909KA2021PTC153732"
    assert len(contexts) == 192
    assert len(facts) > 1500
    assert {u.id for u in units} >= {"INR", "Shares", "Pure", "INRPerShare"}


def test_loop_c_round_trip_diffs_clean(db, parsed, tmp_path):
    """THE Loop C acceptance: regenerate the golden through the engine and
    diff clean (fact-set, signature-based). DB-verified emission must accept
    every filed fact without raising."""
    cin, contexts, units, facts = parsed
    out = tmp_path / "regenerated.xml"
    InstanceBuilder(db).save(out, cin, contexts, units, facts)
    res = diff_instances(GOLDEN, str(out))
    assert res.clean, res.summary()
    assert res.count_a == res.count_b > 1500


def test_regenerated_instance_reparses(db, parsed, tmp_path):
    cin, contexts, units, facts = parsed
    out = tmp_path / "regenerated.xml"
    InstanceBuilder(db).save(out, cin, contexts, units, facts)
    root = etree.parse(str(out)).getroot()
    assert root.tag == f"{{{XBRLI}}}xbrl"
    # dimensions land in scenario, never segment
    assert root.find(f".//{{{XBRLI}}}scenario") is not None
    assert root.find(f".//{{{XBRLI}}}segment") is None

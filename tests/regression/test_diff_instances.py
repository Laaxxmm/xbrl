"""Tests for the Loop C diff harness (tests/regression/diff_instances.py)."""

import os

import pytest
from lxml import etree

from tests.regression.diff_instances import diff_instances, fact_multiset

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GOLDEN = os.path.join(REPO_ROOT, "data", "golden",
                      "Syeds Modern Rice Mills Financials310325.xml")

XBRLI = "http://www.xbrl.org/2003/instance"


# ---------------------------------------------------------------- golden self-diff
def test_golden_diffs_clean_against_itself():
    res = diff_instances(GOLDEN, GOLDEN)
    assert res.clean, res.summary()
    assert res.count_a == res.count_b > 1000   # ~1340 facts in this filing


def test_dropping_a_fact_is_detected(tmp_path):
    root = etree.parse(GOLDEN).getroot()
    fact = next(el for el in root.iter()
                if isinstance(el.tag, str) and el.get("contextRef") is not None)
    fact.getparent().remove(fact)
    p = tmp_path / "dropped.xml"
    etree.ElementTree(root).write(str(p), encoding="UTF-8", xml_declaration=True)
    res = diff_instances(GOLDEN, str(p))
    assert not res.clean
    assert sum(res.only_in_a.values()) >= 1     # the dropped fact is A-only


def test_changing_a_value_is_detected(tmp_path):
    root = etree.parse(GOLDEN).getroot()
    fact = next(el for el in root.iter()
                if isinstance(el.tag, str) and el.get("contextRef") is not None
                and (el.text or "").strip().lstrip("-").isdigit())
    fact.text = str(int(fact.text) + 1)
    p = tmp_path / "changed.xml"
    etree.ElementTree(root).write(str(p), encoding="UTF-8", xml_declaration=True)
    res = diff_instances(GOLDEN, str(p))
    assert not res.clean
    assert res.only_in_a and res.only_in_b       # old value A-only, new value B-only


# ---------------------------------------------------------------- signature blindness
_NS = ('xmlns:xbrli="http://www.xbrl.org/2003/instance" '
       'xmlns:in-gaap="http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap" '
       'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
       'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
       'xmlns="http://www.xbrl.org/2003/instance"')


def _write(tmp_path, name, body):
    xml = f'<?xml version="1.0"?>\n<xbrli:xbrl {_NS}>\n{body}\n</xbrli:xbrl>\n'
    p = tmp_path / name
    p.write_text(xml)
    return str(p)


def test_blind_to_context_and_unit_ids(tmp_path):
    a = _write(tmp_path, "a.xml", '''
      <xbrli:context id="I2025">
        <xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
      </xbrli:context>
      <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
      <in-gaap:ShareCapital contextRef="I2025" unitRef="INR" decimals="0">1000.00</in-gaap:ShareCapital>''')
    b = _write(tmp_path, "b.xml", '''
      <xbrli:context id="completely_different_id">
        <xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
      </xbrli:context>
      <xbrli:unit id="rupees"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
      <in-gaap:ShareCapital contextRef="completely_different_id" unitRef="rupees" decimals="0">1000</in-gaap:ShareCapital>''')
    assert diff_instances(a, b).clean


def test_blind_to_segment_vs_scenario_placement(tmp_path):
    """Dimensions in entity/segment vs scenario must compare equal — the whole
    reason the legacy 'segment' bug didn't change fact identity."""
    seg = _write(tmp_path, "seg.xml", '''
      <xbrli:context id="c1">
        <xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier>
          <xbrli:segment>
            <xbrldi:explicitMember dimension="in-gaap:ClassesOfShareCapitalAxis">in-gaap:EquityShares1Member</xbrldi:explicitMember>
          </xbrli:segment>
        </xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
      </xbrli:context>
      <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
      <in-gaap:ShareCapital contextRef="c1" unitRef="INR" decimals="0">500</in-gaap:ShareCapital>''')
    scen = _write(tmp_path, "scen.xml", '''
      <xbrli:context id="c1">
        <xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
        <xbrli:scenario>
          <xbrldi:explicitMember dimension="in-gaap:ClassesOfShareCapitalAxis">in-gaap:EquityShares1Member</xbrldi:explicitMember>
        </xbrli:scenario>
      </xbrli:context>
      <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
      <in-gaap:ShareCapital contextRef="c1" unitRef="INR" decimals="0">500</in-gaap:ShareCapital>''')
    assert diff_instances(seg, scen).clean


def test_different_dimension_member_is_not_clean(tmp_path):
    base = '''
      <xbrli:context id="c1">
        <xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period>
        <xbrli:scenario>
          <xbrldi:explicitMember dimension="in-gaap:ClassesOfShareCapitalAxis">in-gaap:%s</xbrldi:explicitMember>
        </xbrli:scenario>
      </xbrli:context>
      <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
      <in-gaap:ShareCapital contextRef="c1" unitRef="INR" decimals="0">500</in-gaap:ShareCapital>'''
    a = _write(tmp_path, "a.xml", base % "EquityShares1Member")
    b = _write(tmp_path, "b.xml", base % "PreferenceSharesMember")
    assert not diff_instances(a, b).clean


def test_unprefixed_measure_resolves_via_default_ns(tmp_path):
    """Golden writes bare 'shares'/'pure'; legacy writes 'xbrli:shares'. With
    the default ns = xbrli instance, both resolve to the same measure."""
    a = _write(tmp_path, "a.xml", '''
      <xbrli:context id="c1"><xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period></xbrli:context>
      <xbrli:unit id="Shares"><xbrli:measure>shares</xbrli:measure></xbrli:unit>
      <in-gaap:NumberOfSharesIssued contextRef="c1" unitRef="Shares" decimals="INF">100</in-gaap:NumberOfSharesIssued>''')
    b = _write(tmp_path, "b.xml", '''
      <xbrli:context id="c1"><xbrli:entity><xbrli:identifier scheme="s">CIN</xbrli:identifier></xbrli:entity>
        <xbrli:period><xbrli:instant>2025-03-31</xbrli:instant></xbrli:period></xbrli:context>
      <xbrli:unit id="shares"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>
      <in-gaap:NumberOfSharesIssued contextRef="c1" unitRef="shares" decimals="INF">100</in-gaap:NumberOfSharesIssued>''')
    assert diff_instances(a, b).clean


def test_golden_fact_count_sane():
    facts = fact_multiset(GOLDEN)
    assert sum(facts.values()) > 1000

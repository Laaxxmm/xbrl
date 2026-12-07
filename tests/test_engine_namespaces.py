"""Tests for engine.namespaces — ported config, verified against taxonomy.db."""

import pytest

from engine.namespaces import (
    NAMESPACES, clark, split_qname, resolve_qname, verify_against_db,
    CIN_SCHEME, DEFAULT_TAXONOMY_URL)


def test_db_namespaces_all_known(db):
    """Every namespace the indexed taxonomy uses must be in the config."""
    assert verify_against_db(db) == []


def test_concept_prefixes_match_db_qnames(db):
    prefixes = {r[0].split(":")[0] for r in db.con.execute(
        "SELECT qname FROM elements WHERE qname LIKE '%:%'")}
    for p in prefixes:
        assert p in NAMESPACES, f"DB qname prefix {p!r} missing from NAMESPACES"


def test_clark_and_resolve():
    assert clark("in-gaap", "ShareCapital") == \
        "{http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap}ShareCapital"
    assert split_qname("in-gaap:ShareCapital") == ("in-gaap", "ShareCapital")
    assert split_qname("Plain") == (None, "Plain")
    uri, local = resolve_qname("in-ca:AuditorsAxis")
    assert uri == NAMESPACES["in-ca"] and local == "AuditorsAxis"


def test_resolve_unknown_prefix_raises():
    with pytest.raises(KeyError):
        resolve_qname("bogus:Thing")


def test_constants():
    assert CIN_SCHEME == "http://www.mca.gov.in/CIN"
    assert DEFAULT_TAXONOMY_URL.endswith("in-ci-ent-2016-03-31.xsd")
    assert NAMESPACES["xbrldi"] == "http://xbrl.org/2006/xbrldi"


def test_instance_taxonomy_flags_ind_as_without_parsing_facts(tmp_path):
    """An Ind-AS instance uses namespaces and typed dimensions the C&I engine
    doesn't know; classify it from the declarations so it is ignored with a
    warning instead of raising KeyError from parse_instance."""
    from engine.load import instance_taxonomy
    indas = tmp_path / "indas.xml"
    indas.write_text(
        '<?xml version="1.0"?><xbrli:xbrl '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:ind-as="http://www.icai.org/xbrl/taxonomy/2017-03-31/ind-as">'
        '</xbrli:xbrl>')
    assert instance_taxonomy(str(indas)) == "ind-as"
    ci = tmp_path / "ci.xml"
    ci.write_text(
        '<?xml version="1.0"?><xbrli:xbrl '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:in-gaap="http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap">'
        '</xbrli:xbrl>')
    assert instance_taxonomy(str(ci)) is None
    broken = tmp_path / "broken.xml"
    broken.write_text("<not-xml")
    assert instance_taxonomy(str(broken)) is None

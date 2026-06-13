"""
XBRL namespace configuration — single source for the engine.

Ported from legacy/xbrl_generator/config/namespaces.py (HANDOFF Section 4.5).
The legacy prefix/URI table was verified to match what the C&I 2016 XSDs
declare (the indexer records a `namespace` per element); verify_against_db()
enforces that at runtime so a taxonomy swap can't silently desync the engine.
"""

NAMESPACES = {
    # core XBRL
    "xbrli": "http://www.xbrl.org/2003/instance",
    "link": "http://www.xbrl.org/2003/linkbase",
    "xlink": "http://www.w3.org/1999/xlink",
    "xbrldi": "http://xbrl.org/2006/xbrldi",
    "xbrldt": "http://xbrl.org/2005/xbrldt",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    "iso4217": "http://www.xbrl.org/2003/iso4217",
    # C&I 2016 taxonomy concept namespaces
    "in-gaap": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap",
    "in-ca": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca",
    "in-ci-ent": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap/in-ci-ent",
    "in-ca-ent": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca/in-ca-ent",
    "in-gaap-roles": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap-roles",
    "in-ca-roles": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca-roles",
}

# MCA V3 schema reference (required by the V3 Validation Tool)
DEFAULT_TAXONOMY_URL = (
    "https://www.mca.gov.in/V3XBRL/2016/07/26/Taxonomy/CnI/in-ci-ent-2016-03-31.xsd")
CIN_SCHEME = "http://www.mca.gov.in/CIN"


def clark(prefix: str, local: str) -> str:
    """'in-gaap', 'ShareCapital' -> '{uri}ShareCapital' for lxml."""
    return f"{{{NAMESPACES[prefix]}}}{local}"


def split_qname(qname: str) -> tuple:
    """'in-gaap:ShareCapital' -> ('in-gaap', 'ShareCapital')."""
    if ":" in qname:
        p, l = qname.split(":", 1)
        return p, l
    return None, qname


def resolve_qname(qname: str) -> tuple:
    """'in-gaap:ShareCapital' -> (namespace_uri, local). Raises on unknown
    prefix — the engine must never emit/compare an unresolvable QName."""
    prefix, local = split_qname(qname)
    if prefix is None:
        return None, local
    if prefix not in NAMESPACES:
        raise KeyError(f"unknown namespace prefix in QName {qname!r}")
    return NAMESPACES[prefix], local


def verify_against_db(db) -> list:
    """Return a list of mismatches between the namespaces taxonomy.db actually
    uses (per element / typed domain) and this config. Empty = consistent."""
    uri_to_prefix = {u: p for p, u in NAMESPACES.items()}
    mismatches = []
    rows = db.con.execute(
        "SELECT DISTINCT namespace FROM elements "
        "UNION SELECT DISTINCT namespace FROM typed_domains").fetchall()
    for (uri,) in rows:
        if uri and uri not in uri_to_prefix:
            mismatches.append(f"taxonomy.db uses namespace {uri!r} absent from NAMESPACES")
    return mismatches

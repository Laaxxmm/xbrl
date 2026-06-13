"""
XBRL Namespace Configuration for Indian C&I Taxonomy 2016

This module defines all XML namespaces used in MCA XBRL filings.
"""

from typing import Dict

# =============================================================================
# NAMESPACE DEFINITIONS
# =============================================================================

NAMESPACES: Dict[str, str] = {
    # Core XBRL namespaces
    "xbrli": "http://www.xbrl.org/2003/instance",
    "link": "http://www.xbrl.org/2003/linkbase",
    "xlink": "http://www.w3.org/1999/xlink",
    "xbrldi": "http://xbrl.org/2006/xbrldi",
    "xbrldt": "http://xbrl.org/2005/xbrldt",
    "xl": "http://www.xbrl.org/2003/XLink",
    
    # XML Schema namespaces
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    
    # ISO currency namespace
    "iso4217": "http://www.xbrl.org/2003/iso4217",
    
    # Indian GAAP namespace (main financial elements) - ICAI Taxonomy 2016
    "in-gaap": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap",
    
    # Indian Companies Act namespace (company-specific elements)
    "in-ca": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca",
    
    # Entity-specific namespaces
    "in-ca-ent": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca/in-ca-ent",
    "in-ci-ent": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap/in-ci-ent",
    
    # Type definitions
    "in-ca-types": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca-types",
    
    # Role namespaces
    "in-ca-roles": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca-roles",
    "in-gaap-roles": "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap-roles",
    
    # Reference and numeric namespaces
    "ref": "http://www.xbrl.org/2006/ref",
    "num": "http://www.xbrl.org/dtr/type/numeric",
    "nonnum": "http://www.xbrl.org/dtr/type/non-numeric",
    
    # Negated and net namespaces
    "negated": "http://www.xbrl.org/2009/role/negated",
    "net": "http://www.xbrl.org/2009/role/net",
}

# Default taxonomy schema URL (V3 - required by MCA V3 XBRL Validation Tool)
DEFAULT_TAXONOMY_URL = "https://www.mca.gov.in/V3XBRL/2016/07/26/Taxonomy/CnI/in-ci-ent-2016-03-31.xsd"

# MCA CIN scheme for entity identification
CIN_SCHEME = "http://www.mca.gov.in/CIN"


def get_namespace(prefix: str) -> str:
    """Get namespace URI for a given prefix."""
    if prefix not in NAMESPACES:
        raise ValueError(f"Unknown namespace prefix: {prefix}")
    return NAMESPACES[prefix]


def get_prefixed_name(prefix: str, local_name: str) -> str:
    """Create a prefixed element name."""
    return f"{prefix}:{local_name}"


def parse_prefixed_name(prefixed_name: str) -> tuple:
    """Parse a prefixed name into (prefix, local_name)."""
    if ":" in prefixed_name:
        parts = prefixed_name.split(":", 1)
        return (parts[0], parts[1])
    return (None, prefixed_name)


def build_nsmap() -> Dict[str, str]:
    """Build namespace map for lxml."""
    return NAMESPACES.copy()

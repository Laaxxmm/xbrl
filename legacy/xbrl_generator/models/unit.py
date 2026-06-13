"""
XBRL Unit Model

Models for XBRL unit definitions including simple and compound units.
"""

from typing import Optional, List
from dataclasses import dataclass
from lxml import etree

from ..config.namespaces import NAMESPACES


@dataclass
class XBRLUnit:
    """
    XBRL Unit definition.
    
    Units can be:
    - Simple: Single measure (e.g., INR, shares)
    - Compound: Divide (numerator/denominator) for per-share values
    """
    id: str
    
    # Simple unit
    measure: Optional[str] = None
    
    # Compound unit (divide)
    numerator: Optional[str] = None
    denominator: Optional[str] = None
    
    def is_compound(self) -> bool:
        """Check if this is a compound unit."""
        return self.numerator is not None and self.denominator is not None
    
    def to_xml(self) -> etree._Element:
        """Generate XML element for this unit."""
        unit = etree.Element(
            f"{{{NAMESPACES['xbrli']}}}unit",
            {"id": self.id}
        )
        
        if self.is_compound():
            # Compound unit with divide
            divide = etree.SubElement(unit, f"{{{NAMESPACES['xbrli']}}}divide")
            
            numerator = etree.SubElement(divide, f"{{{NAMESPACES['xbrli']}}}unitNumerator")
            num_measure = etree.SubElement(numerator, f"{{{NAMESPACES['xbrli']}}}measure")
            num_measure.text = self.numerator
            
            denominator = etree.SubElement(divide, f"{{{NAMESPACES['xbrli']}}}unitDenominator")
            denom_measure = etree.SubElement(denominator, f"{{{NAMESPACES['xbrli']}}}measure")
            denom_measure.text = self.denominator
        else:
            # Simple unit
            measure = etree.SubElement(unit, f"{{{NAMESPACES['xbrli']}}}measure")
            measure.text = self.measure
        
        return unit


# =============================================================================
# STANDARD UNITS FOR INDIAN XBRL
# =============================================================================

def get_standard_units() -> List[XBRLUnit]:
    """
    Get the standard units used in Indian XBRL filings.
    
    Returns:
        List of standard XBRLUnit objects
    """
    return [
        # Pure (for ratios, percentages)
        XBRLUnit(
            id="pure",
            measure="xbrli:pure"
        ),
        
        # Shares (for share counts)
        XBRLUnit(
            id="shares",
            measure="xbrli:shares"
        ),
        
        # Indian Rupees (for monetary values)
        XBRLUnit(
            id="INR",
            measure="iso4217:INR"
        ),
        
        # INR per share (for EPS, face value, etc.)
        XBRLUnit(
            id="INRPerShare",
            numerator="iso4217:INR",
            denominator="xbrli:shares"
        ),
    ]


def get_unit_for_type(fact_type: str) -> str:
    """
    Get the appropriate unit ID for a fact type.
    
    Args:
        fact_type: Type of fact (monetary, shares, per_share, pure, etc.)
    
    Returns:
        Unit ID to use
    """
    unit_mapping = {
        "monetary": "INR",
        "shares": "shares",
        "per_share": "INRPerShare",
        "pure": "pure",
        "percentage": "pure",
        "ratio": "pure",
    }
    
    return unit_mapping.get(fact_type.lower())


def get_decimals_for_type(fact_type: str) -> str:
    """
    Get the appropriate decimals value for a fact type.
    
    Args:
        fact_type: Type of fact
    
    Returns:
        Decimals value (int or "INF")
    """
    decimals_mapping = {
        "monetary": "0",      # Whole rupees
        "shares": "INF",      # Exact count
        "per_share": "INF",   # Exact value
        "pure": "INF",        # Exact ratio
        "percentage": "INF",  # Exact percentage
    }
    
    return decimals_mapping.get(fact_type.lower(), "0")

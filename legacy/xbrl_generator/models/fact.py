"""
XBRL Fact Model

Models for XBRL facts including numeric, boolean, and text facts.
"""

from typing import Optional, Union, Any
from decimal import Decimal
from enum import Enum
from dataclasses import dataclass, field
from lxml import etree
import html

from ..config.namespaces import NAMESPACES, parse_prefixed_name


class FactType(str, Enum):
    """Type of XBRL fact."""
    MONETARY = "monetary"
    SHARES = "shares"
    PER_SHARE = "per_share"
    PURE = "pure"  # Ratios, percentages
    BOOLEAN = "boolean"
    TEXT = "text"
    DATE = "date"
    STRING = "string"


@dataclass
class XBRLFact:
    """
    XBRL Fact representation.
    
    A fact is a single piece of data with:
    - Element name (what concept)
    - Context reference (when/who/which dimension)
    - Value (the data)
    - Optional unit reference (for numeric facts)
    """
    element: str
    context_ref: str
    value: Union[str, int, float, Decimal, bool, None] = None
    
    # Numeric fact attributes
    unit_ref: Optional[str] = None
    decimals: Optional[Union[int, str]] = None
    
    # Nil handling
    is_nil: bool = False
    
    # Fact type for validation
    fact_type: FactType = FactType.MONETARY
    
    def get_namespace_and_local(self) -> tuple:
        """Parse element name into (namespace_prefix, local_name)."""
        return parse_prefixed_name(self.element)
    
    def to_xml(self, nsmap: dict = None) -> etree._Element:
        """
        Generate XML element for this fact.
        
        Args:
            nsmap: Namespace map to use
        
        Returns:
            lxml Element representing this fact
        """
        prefix, local_name = self.get_namespace_and_local()
        
        if prefix and prefix in NAMESPACES:
            namespace = NAMESPACES[prefix]
            elem = etree.Element(f"{{{namespace}}}{local_name}", nsmap=nsmap)
        else:
            elem = etree.Element(local_name, nsmap=nsmap)
        
        # Add context reference
        elem.set("contextRef", self.context_ref)
        
        # Handle nil values
        if self.is_nil:
            elem.set(f"{{{NAMESPACES['xsi']}}}nil", "true")
            return elem
        
        # Add unit reference for numeric facts
        if self.unit_ref:
            elem.set("unitRef", self.unit_ref)
        
        # Add decimals for numeric facts
        if self.decimals is not None:
            elem.set("decimals", str(self.decimals))
        
        # Set value
        if self.value is not None:
            if isinstance(self.value, bool):
                elem.text = "true" if self.value else "false"
            elif isinstance(self.value, (int, float, Decimal)):
                # Format numeric values
                if isinstance(self.value, float):
                    # Avoid scientific notation for large numbers
                    if abs(self.value) >= 1e10 or (self.value != 0 and abs(self.value) < 1e-4):
                        elem.text = f"{self.value:.0f}" if self.value == int(self.value) else str(self.value)
                    else:
                        elem.text = str(self.value)
                else:
                    elem.text = str(self.value)
            else:
                # Text/string values - escape HTML if needed
                elem.text = str(self.value)
        
        return elem


@dataclass
class TextBlockFact(XBRLFact):
    """
    Special fact for text block disclosures.
    
    Text blocks contain HTML content and need special handling for escaping.
    """
    fact_type: FactType = field(default=FactType.TEXT)
    
    def to_xml(self, nsmap: dict = None) -> etree._Element:
        """Generate XML with properly escaped HTML content."""
        prefix, local_name = self.get_namespace_and_local()
        
        if prefix and prefix in NAMESPACES:
            namespace = NAMESPACES[prefix]
            elem = etree.Element(f"{{{namespace}}}{local_name}", nsmap=nsmap)
        else:
            elem = etree.Element(local_name, nsmap=nsmap)
        
        elem.set("contextRef", self.context_ref)
        
        if self.is_nil:
            elem.set(f"{{{NAMESPACES['xsi']}}}nil", "true")
            return elem
        
        # HTML content needs to be escaped
        if self.value:
            elem.text = html.escape(str(self.value))
        
        return elem


# =============================================================================
# FACT FACTORY FUNCTIONS
# =============================================================================

def create_monetary_fact(
    element: str,
    context_ref: str,
    value: Union[int, float, Decimal],
    decimals: int = 0
) -> XBRLFact:
    """Create a monetary fact with INR unit."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        unit_ref="INR",
        decimals=decimals,
        fact_type=FactType.MONETARY
    )


def create_shares_fact(
    element: str,
    context_ref: str,
    value: int
) -> XBRLFact:
    """Create a share count fact."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        unit_ref="shares",
        decimals="INF",
        fact_type=FactType.SHARES
    )


def create_per_share_fact(
    element: str,
    context_ref: str,
    value: Union[float, Decimal]
) -> XBRLFact:
    """Create a per-share monetary fact (e.g., EPS, face value)."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        unit_ref="INRPerShare",
        decimals="INF",
        fact_type=FactType.PER_SHARE
    )


def create_pure_fact(
    element: str,
    context_ref: str,
    value: Union[float, Decimal]
) -> XBRLFact:
    """Create a pure numeric fact (ratio, percentage)."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        unit_ref="pure",
        decimals="INF",
        fact_type=FactType.PURE
    )


def create_boolean_fact(
    element: str,
    context_ref: str,
    value: bool
) -> XBRLFact:
    """Create a boolean fact."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        fact_type=FactType.BOOLEAN
    )


def create_text_fact(
    element: str,
    context_ref: str,
    value: str
) -> XBRLFact:
    """Create a text/string fact."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        fact_type=FactType.STRING
    )


def create_date_fact(
    element: str,
    context_ref: str,
    value: str  # ISO format date string
) -> XBRLFact:
    """Create a date fact."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=value,
        fact_type=FactType.DATE
    )


def create_text_block_fact(
    element: str,
    context_ref: str,
    html_content: str
) -> TextBlockFact:
    """Create a text block disclosure fact with HTML content."""
    return TextBlockFact(
        element=element,
        context_ref=context_ref,
        value=html_content
    )


def create_nil_fact(
    element: str,
    context_ref: str,
    unit_ref: Optional[str] = None
) -> XBRLFact:
    """Create a nil (empty) fact."""
    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=None,
        unit_ref=unit_ref,
        is_nil=True
    )

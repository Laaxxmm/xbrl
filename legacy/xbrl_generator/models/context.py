"""
XBRL Context Model

Models for XBRL context definitions including base contexts and dimensional contexts.
"""

from datetime import date
from typing import List, Optional, Union
from enum import Enum
from dataclasses import dataclass, field
from lxml import etree

from ..config.namespaces import NAMESPACES, CIN_SCHEME


class PeriodType(str, Enum):
    """XBRL period type."""
    INSTANT = "instant"
    DURATION = "duration"


class ContextPeriod(str, Enum):
    """Standard context periods for Indian XBRL."""
    D_CY = "D_CY"    # Duration Current Year
    I_CY = "I_CY"    # Instant Current Year
    D_PY = "D_PY"    # Duration Previous Year
    I_PY = "I_PY"    # Instant Previous Year
    I_PPY = "I_PPY"  # Instant Previous-Previous Year


@dataclass
class DimensionMember:
    """
    Represents a dimension-member pair in a dimensional context.
    
    Can be either:
    - Explicit dimension: axis + member (both are QNames)
    - Typed dimension: axis + typed_value (member is a value, not QName)
    """
    axis: str
    member: Optional[str] = None
    is_typed: bool = False
    typed_value: Optional[str] = None
    typed_domain: Optional[str] = None
    
    def to_xml(self, parent: etree._Element) -> None:
        """Add dimension member to scenario element."""
        if self.is_typed:
            # Typed dimension
            typed_member = etree.SubElement(
                parent,
                f"{{{NAMESPACES['xbrldi']}}}typedMember",
                {f"dimension": self.axis}
            )
            # Parse the domain to get namespace and local name
            if self.typed_domain:
                prefix, local = self.typed_domain.split(":", 1) if ":" in self.typed_domain else (None, self.typed_domain)
                if prefix and prefix in NAMESPACES:
                    domain_elem = etree.SubElement(
                        typed_member,
                        f"{{{NAMESPACES[prefix]}}}{local}"
                    )
                    domain_elem.text = str(self.typed_value)
        else:
            # Explicit dimension
            etree.SubElement(
                parent,
                f"{{{NAMESPACES['xbrldi']}}}explicitMember",
                {"dimension": self.axis}
            ).text = self.member


@dataclass
class XBRLContext:
    """
    XBRL Context definition.
    
    A context defines the entity, period, and optional dimensions for facts.
    """
    id: str
    entity_identifier: str
    period_type: PeriodType
    entity_scheme: str = CIN_SCHEME
    
    # For instant periods
    instant_date: Optional[date] = None
    
    # For duration periods
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    
    # Dimensional information
    dimensions: List[DimensionMember] = field(default_factory=list)
    
    def is_dimensional(self) -> bool:
        """Check if context has dimensions."""
        return len(self.dimensions) > 0
    
    def to_xml(self) -> etree._Element:
        """Generate XML element for this context."""
        nsmap = {
            None: NAMESPACES["xbrli"],
            "xbrldi": NAMESPACES["xbrldi"],
        }
        
        # Create context element
        context = etree.Element(
            f"{{{NAMESPACES['xbrli']}}}context",
            {"id": self.id},
            nsmap=nsmap
        )
        
        # Entity
        entity = etree.SubElement(context, f"{{{NAMESPACES['xbrli']}}}entity")
        identifier = etree.SubElement(
            entity,
            f"{{{NAMESPACES['xbrli']}}}identifier",
            {"scheme": self.entity_scheme}
        )
        identifier.text = self.entity_identifier
        
        # Period
        period = etree.SubElement(context, f"{{{NAMESPACES['xbrli']}}}period")
        
        if self.period_type == PeriodType.INSTANT or self.period_type == "instant":
            instant = etree.SubElement(period, f"{{{NAMESPACES['xbrli']}}}instant")
            instant.text = self.instant_date.isoformat() if self.instant_date else ""
        else:
            start = etree.SubElement(period, f"{{{NAMESPACES['xbrli']}}}startDate")
            start.text = self.start_date.isoformat() if self.start_date else ""
            end = etree.SubElement(period, f"{{{NAMESPACES['xbrli']}}}endDate")
            end.text = self.end_date.isoformat() if self.end_date else ""
        
        # Scenario (for dimensions)
        if self.dimensions:
            scenario = etree.SubElement(entity, f"{{{NAMESPACES['xbrli']}}}segment")
            for dim in self.dimensions:
                dim.to_xml(scenario)
        
        return context


# =============================================================================
# CONTEXT FACTORY FUNCTIONS
# =============================================================================

def create_base_contexts(
    cin: str,
    cy_start: date,
    cy_end: date,
    py_start: date,
    py_end: date,
    ppy_end: date
) -> List[XBRLContext]:
    """
    Create the 5 standard base contexts for Indian XBRL.
    
    Args:
        cin: Company CIN
        cy_start: Current year start date
        cy_end: Current year end date (also instant date for I_CY)
        py_start: Previous year start date
        py_end: Previous year end date (also instant date for I_PY)
        ppy_end: Previous-previous year end date (instant date for I_PPY)
    
    Returns:
        List of 5 base XBRLContext objects
    """
    contexts = [
        # Duration Current Year
        XBRLContext(
            id="D_CY",
            entity_identifier=cin,
            period_type=PeriodType.DURATION,
            start_date=cy_start,
            end_date=cy_end
        ),
        
        # Instant Current Year
        XBRLContext(
            id="I_CY",
            entity_identifier=cin,
            period_type=PeriodType.INSTANT,
            instant_date=cy_end
        ),
        
        # Duration Previous Year
        XBRLContext(
            id="D_PY",
            entity_identifier=cin,
            period_type=PeriodType.DURATION,
            start_date=py_start,
            end_date=py_end
        ),
        
        # Instant Previous Year
        XBRLContext(
            id="I_PY",
            entity_identifier=cin,
            period_type=PeriodType.INSTANT,
            instant_date=py_end
        ),
        
        # Instant Previous-Previous Year
        XBRLContext(
            id="I_PPY",
            entity_identifier=cin,
            period_type=PeriodType.INSTANT,
            instant_date=ppy_end
        ),
    ]
    
    return contexts


def create_dimensional_context(
    base_context: XBRLContext,
    dimensions: List[DimensionMember],
    id_suffix: str
) -> XBRLContext:
    """
    Create a dimensional context based on a base context.
    
    Args:
        base_context: The base context to extend
        dimensions: List of dimension members to add
        id_suffix: Suffix to append to the context ID
    
    Returns:
        New XBRLContext with dimensions
    """
    return XBRLContext(
        id=f"{base_context.id}_{id_suffix}",
        entity_scheme=base_context.entity_scheme,
        entity_identifier=base_context.entity_identifier,
        period_type=base_context.period_type,
        instant_date=base_context.instant_date,
        start_date=base_context.start_date,
        end_date=base_context.end_date,
        dimensions=dimensions
    )


def create_typed_dimension_context(
    base_context: XBRLContext,
    axis: str,
    domain: str,
    value: Union[str, int],
    id_suffix: str
) -> XBRLContext:
    """
    Create a context with a typed dimension.
    
    Used for director, auditor, and related party contexts.
    
    Args:
        base_context: The base context to extend
        axis: Dimension axis (e.g., in-ca:KeyManagerialPersonnelsAndDirectorsAxis)
        domain: Domain element (e.g., in-ca:KeyManagerialPersonnelsAndDirectorsDomain)
        value: The typed value (e.g., "1" for first director)
        id_suffix: Suffix for context ID
    
    Returns:
        New XBRLContext with typed dimension
    """
    dimension = DimensionMember(
        axis=axis,
        is_typed=True,
        typed_domain=domain,
        typed_value=str(value)
    )
    
    return create_dimensional_context(base_context, [dimension], id_suffix)

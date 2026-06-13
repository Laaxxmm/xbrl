"""
XML Builder

Assembles all XBRL components into a complete XML instance document.
Handles proper XML structure, namespace declarations, and formatting.
"""

from pathlib import Path
from typing import List, Optional, Union
from lxml import etree

from ..config.namespaces import NAMESPACES, DEFAULT_TAXONOMY_URL
from ..models.context import XBRLContext
from ..models.unit import XBRLUnit, get_standard_units
from ..models.fact import XBRLFact


class XMLBuilder:
    """
    Builds XBRL XML instance documents.
    
    Assembles contexts, units, and facts into a properly structured
    XBRL instance document with all required namespaces and schema references.
    """
    
    def __init__(
        self,
        taxonomy_url: str = DEFAULT_TAXONOMY_URL,
        company_name: str = "",
        cin: str = ""
    ):
        self.taxonomy_url = taxonomy_url
        self.company_name = company_name
        self.cin = cin
        
        self.contexts: List[XBRLContext] = []
        self.units: List[XBRLUnit] = []
        self.facts: List[XBRLFact] = []
        
        # Initialize with standard units
        self.units = get_standard_units()
    
    def set_contexts(self, contexts: List[XBRLContext]):
        """Set the contexts for the document."""
        self.contexts = contexts
    
    def set_units(self, units: List[XBRLUnit]):
        """Set custom units (replaces standard units)."""
        self.units = units
    
    def add_unit(self, unit: XBRLUnit):
        """Add a unit to the document."""
        self.units.append(unit)
    
    def set_facts(self, facts: List[XBRLFact]):
        """Set the facts for the document."""
        self.facts = facts
    
    def add_facts(self, facts: List[XBRLFact]):
        """Add facts to the document."""
        self.facts.extend(facts)
    
    def _build_nsmap(self) -> dict:
        """Build the namespace map for the root element."""
        # Start with default namespace as xbrli
        nsmap = {None: NAMESPACES["xbrli"]}
        
        # Add all other namespaces
        for prefix, uri in NAMESPACES.items():
            if prefix != "xbrli":  # Already set as default
                nsmap[prefix] = uri
        
        return nsmap
    
    def _create_root_element(self, nsmap: dict) -> etree._Element:
        """Create the root xbrl element with schema reference."""
        # Create root element
        root = etree.Element(
            f"{{{NAMESPACES['xbrli']}}}xbrl",
            nsmap=nsmap
        )
        
        # Add schema reference
        root.set(
            f"{{{NAMESPACES['xsi']}}}schemaLocation",
            f"{NAMESPACES['in-ci-ent']} {self.taxonomy_url}"
        )
        
        # Add link:schemaRef
        schema_ref = etree.SubElement(
            root,
            f"{{{NAMESPACES['link']}}}schemaRef",
            {
                f"{{{NAMESPACES['xlink']}}}type": "simple",
                f"{{{NAMESPACES['xlink']}}}href": self.taxonomy_url
            }
        )
        
        return root
    
    def _add_contexts(self, root: etree._Element):
        """Add all contexts to the document."""
        for context in self.contexts:
            ctx_elem = self._build_context_element(context)
            root.append(ctx_elem)
    
    def _build_context_element(self, context: XBRLContext) -> etree._Element:
        """Build a context XML element."""
        ctx = etree.Element(
            f"{{{NAMESPACES['xbrli']}}}context",
            {"id": context.id}
        )
        
        # Entity
        entity = etree.SubElement(ctx, f"{{{NAMESPACES['xbrli']}}}entity")
        identifier = etree.SubElement(
            entity,
            f"{{{NAMESPACES['xbrli']}}}identifier",
            {"scheme": context.entity_scheme}
        )
        identifier.text = context.entity_identifier
        
        # Segment (for dimensions)
        if context.dimensions:
            segment = etree.SubElement(entity, f"{{{NAMESPACES['xbrli']}}}segment")
            for dim in context.dimensions:
                self._add_dimension_member(segment, dim)
        
        # Period
        period = etree.SubElement(ctx, f"{{{NAMESPACES['xbrli']}}}period")
        
        if context.period_type == "instant" or context.period_type.value == "instant":
            instant = etree.SubElement(period, f"{{{NAMESPACES['xbrli']}}}instant")
            instant.text = context.instant_date.isoformat() if context.instant_date else ""
        else:
            start = etree.SubElement(period, f"{{{NAMESPACES['xbrli']}}}startDate")
            start.text = context.start_date.isoformat() if context.start_date else ""
            end = etree.SubElement(period, f"{{{NAMESPACES['xbrli']}}}endDate")
            end.text = context.end_date.isoformat() if context.end_date else ""
        
        return ctx
    
    def _add_dimension_member(self, parent: etree._Element, dim):
        """Add a dimension member to segment element."""
        if dim.is_typed:
            # Typed dimension
            typed_member = etree.SubElement(
                parent,
                f"{{{NAMESPACES['xbrldi']}}}typedMember",
                {"dimension": dim.axis}
            )
            
            # Parse domain and create child element
            if dim.typed_domain:
                if ":" in dim.typed_domain:
                    prefix, local = dim.typed_domain.split(":", 1)
                    if prefix in NAMESPACES:
                        domain_elem = etree.SubElement(
                            typed_member,
                            f"{{{NAMESPACES[prefix]}}}{local}"
                        )
                        domain_elem.text = str(dim.typed_value)
        else:
            # Explicit dimension
            explicit = etree.SubElement(
                parent,
                f"{{{NAMESPACES['xbrldi']}}}explicitMember",
                {"dimension": dim.axis}
            )
            explicit.text = dim.member
    
    def _add_units(self, root: etree._Element):
        """Add all units to the document."""
        for unit in self.units:
            unit_elem = self._build_unit_element(unit)
            root.append(unit_elem)
    
    def _build_unit_element(self, unit: XBRLUnit) -> etree._Element:
        """Build a unit XML element."""
        unit_elem = etree.Element(
            f"{{{NAMESPACES['xbrli']}}}unit",
            {"id": unit.id}
        )
        
        if unit.is_compound():
            # Divide structure
            divide = etree.SubElement(unit_elem, f"{{{NAMESPACES['xbrli']}}}divide")
            
            numerator = etree.SubElement(divide, f"{{{NAMESPACES['xbrli']}}}unitNumerator")
            num_measure = etree.SubElement(numerator, f"{{{NAMESPACES['xbrli']}}}measure")
            num_measure.text = unit.numerator
            
            denominator = etree.SubElement(divide, f"{{{NAMESPACES['xbrli']}}}unitDenominator")
            denom_measure = etree.SubElement(denominator, f"{{{NAMESPACES['xbrli']}}}measure")
            denom_measure.text = unit.denominator
        else:
            # Simple measure
            measure = etree.SubElement(unit_elem, f"{{{NAMESPACES['xbrli']}}}measure")
            measure.text = unit.measure
        
        return unit_elem
    
    def _add_facts(self, root: etree._Element):
        """Add all facts to the document."""
        for fact in self.facts:
            fact_elem = self._build_fact_element(fact)
            root.append(fact_elem)
    
    def _build_fact_element(self, fact: XBRLFact) -> etree._Element:
        """Build a fact XML element."""
        # Parse element name
        if ":" in fact.element:
            prefix, local_name = fact.element.split(":", 1)
            if prefix in NAMESPACES:
                elem = etree.Element(f"{{{NAMESPACES[prefix]}}}{local_name}")
            else:
                elem = etree.Element(local_name)
        else:
            elem = etree.Element(fact.element)
        
        # Add context reference
        elem.set("contextRef", fact.context_ref)
        
        # Handle nil values
        if fact.is_nil:
            elem.set(f"{{{NAMESPACES['xsi']}}}nil", "true")
            return elem
        
        # Add unit for numeric facts
        if fact.unit_ref:
            elem.set("unitRef", fact.unit_ref)
        
        # Add decimals for numeric facts
        if fact.decimals is not None:
            elem.set("decimals", str(fact.decimals))
        
        # Set value
        if fact.value is not None:
            if isinstance(fact.value, bool):
                elem.text = "true" if fact.value else "false"
            else:
                elem.text = str(fact.value)
        
        return elem
    
    def build(self) -> etree._Element:
        """
        Build the complete XBRL document.
        
        Returns:
            lxml Element representing the complete document
        """
        # Build namespace map
        nsmap = self._build_nsmap()
        
        # Create root
        root = self._create_root_element(nsmap)
        
        # Add contexts
        self._add_contexts(root)
        
        # Add units
        self._add_units(root)
        
        # Add facts
        self._add_facts(root)
        
        return root
    
    def to_string(self, pretty_print: bool = True) -> str:
        """
        Build document and return as string.
        
        Args:
            pretty_print: If True, format with indentation
        
        Returns:
            XML string
        """
        root = self.build()
        return etree.tostring(
            root,
            pretty_print=pretty_print,
            xml_declaration=True,
            encoding="UTF-8"
        ).decode("UTF-8")
    
    def to_bytes(self, pretty_print: bool = True) -> bytes:
        """
        Build document and return as bytes.
        
        Args:
            pretty_print: If True, format with indentation
        
        Returns:
            XML bytes
        """
        root = self.build()
        return etree.tostring(
            root,
            pretty_print=pretty_print,
            xml_declaration=True,
            encoding="UTF-8"
        )
    
    def save(self, output_path: Union[str, Path], pretty_print: bool = True):
        """
        Build document and save to file.
        
        Args:
            output_path: Path to save the XML file
            pretty_print: If True, format with indentation
        """
        path = Path(output_path)
        
        # Build document
        root = self.build()
        
        # Create ElementTree and save
        tree = etree.ElementTree(root)
        tree.write(
            str(path),
            pretty_print=pretty_print,
            xml_declaration=True,
            encoding="UTF-8"
        )
        
        return path


class XBRLDocumentBuilder:
    """
    High-level builder for XBRL documents.
    
    Provides a fluent interface for building complete XBRL instances.
    """
    
    def __init__(self, taxonomy_url: str = DEFAULT_TAXONOMY_URL):
        self.builder = XMLBuilder(taxonomy_url)
        self._contexts = []
        self._units = get_standard_units()
        self._facts = []
    
    def with_company(self, company_name: str, cin: str) -> 'XBRLDocumentBuilder':
        """Set company information."""
        self.builder.company_name = company_name
        self.builder.cin = cin
        return self
    
    def with_contexts(self, contexts: List[XBRLContext]) -> 'XBRLDocumentBuilder':
        """Add contexts to the document."""
        self._contexts.extend(contexts)
        return self
    
    def with_units(self, units: List[XBRLUnit]) -> 'XBRLDocumentBuilder':
        """Set custom units."""
        self._units = units
        return self
    
    def with_facts(self, facts: List[XBRLFact]) -> 'XBRLDocumentBuilder':
        """Add facts to the document."""
        self._facts.extend(facts)
        return self
    
    def build(self) -> etree._Element:
        """Build the document."""
        self.builder.set_contexts(self._contexts)
        self.builder.set_units(self._units)
        self.builder.set_facts(self._facts)
        return self.builder.build()
    
    def save(self, output_path: Union[str, Path]) -> Path:
        """Build and save the document."""
        self.builder.set_contexts(self._contexts)
        self.builder.set_units(self._units)
        self.builder.set_facts(self._facts)
        return self.builder.save(output_path)
    
    def to_string(self) -> str:
        """Build and return as string."""
        self.builder.set_contexts(self._contexts)
        self.builder.set_units(self._units)
        self.builder.set_facts(self._facts)
        return self.builder.to_string()

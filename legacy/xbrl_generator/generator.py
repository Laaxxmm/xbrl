"""
XBRL Generator - Main Class

The primary interface for generating XBRL instance documents.
Orchestrates all components: parsing, mapping, context generation,
fact generation, validation, and XML building.
"""

from pathlib import Path
from typing import List, Dict, Optional, Union
from dataclasses import dataclass, field

from .config.namespaces import DEFAULT_TAXONOMY_URL
from .models.company import CompanyConfig
from .models.context import XBRLContext
from .models.unit import XBRLUnit, get_standard_units
from .models.fact import XBRLFact
from .parsers.config_parser import ConfigParser
from .parsers.excel_parser import ExcelParser, FinancialDataRow
from .mappers.element_mapper import ElementMapper
from .mappers.dimension_mapper import DimensionMapper
from .generators.context_generator import ContextGenerator
from .generators.fact_generator import FactGenerator
from .generators.xml_builder import XMLBuilder
from .validators.business_rules import BusinessRulesValidator, ValidationError, Severity


@dataclass
class GenerationResult:
    """Result of XBRL generation."""
    success: bool
    output_path: Optional[Path] = None
    xml_content: Optional[str] = None
    context_count: int = 0
    fact_count: int = 0
    validation_errors: List[ValidationError] = field(default_factory=list)
    warnings: List[ValidationError] = field(default_factory=list)
    
    def get_summary(self) -> Dict:
        """Get generation summary."""
        return {
            "success": self.success,
            "output_path": str(self.output_path) if self.output_path else None,
            "contexts": self.context_count,
            "facts": self.fact_count,
            "errors": len(self.validation_errors),
            "warnings": len(self.warnings)
        }


class XBRLGenerator:
    """
    Main XBRL Generator class.
    
    This is the primary interface for generating XBRL instance documents.
    It orchestrates all the component modules to produce valid XBRL output.
    
    Usage:
        generator = XBRLGenerator(company_config)
        generator.load_financial_data("financials.xlsx")
        result = generator.generate("output.xml")
        
        if result.success:
            print(f"Generated {result.fact_count} facts")
        else:
            for error in result.validation_errors:
                print(f"Error: {error.message}")
    """
    
    def __init__(
        self,
        company_config: Union[CompanyConfig, str, Path, Dict],
        element_mapper: ElementMapper = None,
        dimension_mapper: DimensionMapper = None,
        taxonomy_url: str = DEFAULT_TAXONOMY_URL
    ):
        """
        Initialize the XBRL Generator.
        
        Args:
            company_config: Company configuration (CompanyConfig, path to JSON, or dict)
            element_mapper: Custom element mapper (optional)
            dimension_mapper: Custom dimension mapper (optional)
            taxonomy_url: URL to the taxonomy schema
        """
        # Load company configuration
        if isinstance(company_config, CompanyConfig):
            self.company = company_config
        elif isinstance(company_config, dict):
            self.company = ConfigParser.parse_dict(company_config)
        else:
            self.company = ConfigParser.parse(company_config)
        
        # Initialize mappers
        self.element_mapper = element_mapper or ElementMapper()
        self.dimension_mapper = dimension_mapper or DimensionMapper()
        
        # Initialize generators
        self.context_generator = ContextGenerator(self.company, self.dimension_mapper)
        self.fact_generator = FactGenerator(self.company, self.element_mapper)
        
        # Store configuration
        self.taxonomy_url = taxonomy_url
        
        # State
        self.contexts: List[XBRLContext] = []
        self.units: List[XBRLUnit] = get_standard_units()
        self.facts: List[XBRLFact] = []
        self.financial_data: Dict[str, List[FinancialDataRow]] = {}
        
        # Flags
        self._contexts_generated = False
        self._company_facts_generated = False
        self._docx_paths = {}

    def set_docx_paths(self, directors_report: str = None,
                       auditors_report: str = None,
                       accounting_policies: str = None):
        """Set paths to DOCX files for text block content."""
        self._docx_paths = {
            'directors_report': directors_report,
            'auditors_report': auditors_report,
            'accounting_policies': accounting_policies,
        }
        return self

    def load_financial_data(
        self,
        excel_path: Union[str, Path],
        include_py: bool = True,
        include_ppy: bool = False
    ) -> 'XBRLGenerator':
        """
        Load financial data from Excel file.
        
        Args:
            excel_path: Path to the financial data Excel file
            include_py: Include previous year data
            include_ppy: Include previous-previous year data (for opening balances)
        
        Returns:
            Self for method chaining
        """
        from .parsers.smart_excel_parser import detect_excel_format, SmartExcelParser

        self._excel_path = str(excel_path)

        fmt = detect_excel_format(excel_path)
        if fmt == "real_fs":
            parser = SmartExcelParser(excel_path)
        else:
            parser = ExcelParser(excel_path)

        self.financial_data = parser.parse_all()

        # Generate facts from all sheets
        for category, data_rows in self.financial_data.items():
            self.fact_generator.generate_from_data_rows(
                data_rows,
                include_py=include_py,
                include_ppy=include_ppy
            )

        parser.close()
        return self
    
    def load_data_rows(
        self,
        data_rows: List[FinancialDataRow],
        include_py: bool = True,
        include_ppy: bool = False
    ) -> 'XBRLGenerator':
        """
        Load financial data from pre-parsed data rows.
        
        Args:
            data_rows: List of FinancialDataRow objects
            include_py: Include previous year data
            include_ppy: Include previous-previous year data
        
        Returns:
            Self for method chaining
        """
        self.fact_generator.generate_from_data_rows(
            data_rows,
            include_py=include_py,
            include_ppy=include_ppy
        )
        return self
    
    def add_fact(self, fact: XBRLFact) -> 'XBRLGenerator':
        """
        Add a single fact.
        
        Args:
            fact: XBRLFact to add
        
        Returns:
            Self for method chaining
        """
        self.fact_generator.facts.append(fact)
        return self
    
    def add_facts(self, facts: List[XBRLFact]) -> 'XBRLGenerator':
        """
        Add multiple facts.
        
        Args:
            facts: List of XBRLFact objects
        
        Returns:
            Self for method chaining
        """
        self.fact_generator.facts.extend(facts)
        return self
    
    def generate_contexts(self) -> 'XBRLGenerator':
        """
        Generate all required contexts.
        
        Returns:
            Self for method chaining
        """
        self.contexts = self.context_generator.generate_all()
        self._contexts_generated = True
        return self
    
    def generate_company_facts(self) -> 'XBRLGenerator':
        """
        Generate facts from company configuration.
        
        Includes company identification, directors, auditor, etc.
        
        Returns:
            Self for method chaining
        """
        self.fact_generator.generate_all_company_facts()
        self._company_facts_generated = True
        return self
    
    def validate(self, strict: bool = False) -> List[ValidationError]:
        """
        Validate generated facts.
        
        Args:
            strict: If True, treat warnings as errors
        
        Returns:
            List of validation errors
        """
        all_facts = self.fact_generator.get_all_facts()
        validator = BusinessRulesValidator(all_facts, strict=strict)
        return validator.validate_all()
    
    def generate(
        self,
        output_path: Union[str, Path] = None,
        validate_first: bool = True,
        fail_on_warnings: bool = False
    ) -> GenerationResult:
        """
        Generate the XBRL instance document.
        
        Args:
            output_path: Path to save the output (optional, returns string if None)
            validate_first: Run validation before generating
            fail_on_warnings: Treat warnings as errors
        
        Returns:
            GenerationResult with status and content
        """
        # Ensure contexts are generated
        if not self._contexts_generated:
            self.generate_contexts()
        
        # Ensure company facts are generated
        if not self._company_facts_generated:
            self.generate_company_facts()

        # Generate text block facts (mandatory disclosures)
        from .generators.textblock_generator import TextBlockGenerator
        tb_gen = TextBlockGenerator()

        # Inject DOCX content if available
        if hasattr(self, '_docx_paths'):
            from .parsers.docx_parser import parse_docx_to_html
            for key, path in self._docx_paths.items():
                if path:
                    content = parse_docx_to_html(path)
                    if key == 'directors_report':
                        tb_gen.set_directors_report(content)
                    elif key == 'auditors_report':
                        tb_gen.set_auditors_report(content)
                    elif key == 'accounting_policies':
                        tb_gen.set_accounting_policies(content)

        tb_facts = tb_gen.generate_all()
        self.fact_generator.facts.extend(tb_facts)

        # Generate dimensional facts (share capital, directors, auditor, KMP)
        from .generators.dimensional_generator import DimensionalFactGenerator
        dim_gen = DimensionalFactGenerator(self.company)
        dim_facts = dim_gen.generate_all()
        self.fact_generator.facts.extend(dim_facts)

        # Collect all dimensional context IDs
        all_dim_ctx_ids = set(dim_gen.get_contexts_needed())

        # Generate PPE movement schedule if fixed assets data available
        if hasattr(self, '_excel_path') and self._excel_path:
            try:
                from .generators.ppe_generator import PPEGenerator
                ppe_gen = PPEGenerator(self.company)
                if ppe_gen.parse_fixed_assets_sheet(self._excel_path):
                    ppe_facts = ppe_gen.generate_facts()
                    self.fact_generator.facts.extend(ppe_facts)
                    all_dim_ctx_ids.update(ppe_gen.get_context_ids())
            except Exception:
                pass

        dim_context_ids = list(all_dim_ctx_ids)
        for ctx_id in dim_context_ids:
            if ctx_id not in {c.id for c in self.contexts}:
                # Create context based on ID pattern
                from .models.context import XBRLContext, PeriodType
                rp = self.company.reporting_period
                if "_I_CY_" in ctx_id or ctx_id.endswith("_I_CY"):
                    ctx = XBRLContext(id=ctx_id, entity_identifier=self.company.cin,
                                     period_type=PeriodType.INSTANT,
                                     instant_date=rp.cy_end)
                elif "_I_PY_" in ctx_id or ctx_id.endswith("_I_PY"):
                    ctx = XBRLContext(id=ctx_id, entity_identifier=self.company.cin,
                                     period_type=PeriodType.INSTANT,
                                     instant_date=rp.py_end)
                elif "_I_PPY_" in ctx_id or ctx_id.endswith("_I_PPY"):
                    ppy = rp.py_start.replace(year=rp.py_start.year - 1)
                    ctx = XBRLContext(id=ctx_id, entity_identifier=self.company.cin,
                                     period_type=PeriodType.INSTANT,
                                     instant_date=ppy)
                elif "_D_PY_" in ctx_id or ctx_id.endswith("_D_PY"):
                    ctx = XBRLContext(id=ctx_id, entity_identifier=self.company.cin,
                                     period_type=PeriodType.DURATION,
                                     start_date=rp.py_start, end_date=rp.py_end)
                else:  # D_CY default
                    ctx = XBRLContext(id=ctx_id, entity_identifier=self.company.cin,
                                     period_type=PeriodType.DURATION,
                                     start_date=rp.cy_start, end_date=rp.cy_end)
                self.contexts.append(ctx)

        # Generate mandatory zero-value facts (fills taxonomy gaps)
        from .generators.mandatory_facts import generate_mandatory_zero_facts
        mandatory_facts = generate_mandatory_zero_facts(self.fact_generator.facts)
        self.fact_generator.facts.extend(mandatory_facts)

        # Get all facts
        all_facts = self.fact_generator.get_all_facts()

        # Validate if requested
        validation_errors = []
        warnings = []

        if validate_first:
            validator = BusinessRulesValidator(all_facts)
            validator.validate_all()
            validation_errors = validator.get_errors()
            warnings = validator.get_warnings()
            
            # Check if we should fail
            if validation_errors:
                return GenerationResult(
                    success=False,
                    context_count=len(self.contexts),
                    fact_count=len(all_facts),
                    validation_errors=validation_errors,
                    warnings=warnings
                )
            
            if fail_on_warnings and warnings:
                return GenerationResult(
                    success=False,
                    context_count=len(self.contexts),
                    fact_count=len(all_facts),
                    validation_errors=validation_errors,
                    warnings=warnings
                )
        
        # Build XML
        builder = XMLBuilder(
            taxonomy_url=self.taxonomy_url,
            company_name=self.company.name,
            cin=self.company.cin
        )
        
        builder.set_contexts(self.contexts)
        builder.set_units(self.units)
        builder.set_facts(all_facts)
        
        # Generate output
        if output_path:
            path = Path(output_path)
            builder.save(path)
            return GenerationResult(
                success=True,
                output_path=path,
                context_count=len(self.contexts),
                fact_count=len(all_facts),
                validation_errors=validation_errors,
                warnings=warnings
            )
        else:
            xml_content = builder.to_string()
            return GenerationResult(
                success=True,
                xml_content=xml_content,
                context_count=len(self.contexts),
                fact_count=len(all_facts),
                validation_errors=validation_errors,
                warnings=warnings
            )
    
    def get_statistics(self) -> Dict:
        """Get generation statistics."""
        all_facts = self.fact_generator.get_all_facts()
        
        # Count facts by element namespace
        namespace_counts = {}
        for fact in all_facts:
            if ":" in fact.element:
                ns = fact.element.split(":")[0]
            else:
                ns = "unknown"
            namespace_counts[ns] = namespace_counts.get(ns, 0) + 1
        
        # Count facts by context type
        context_type_counts = {"CY": 0, "PY": 0, "PPY": 0, "other": 0}
        for fact in all_facts:
            if "CY" in fact.context_ref:
                context_type_counts["CY"] += 1
            elif "PY" in fact.context_ref:
                context_type_counts["PY"] += 1
            elif "PPY" in fact.context_ref:
                context_type_counts["PPY"] += 1
            else:
                context_type_counts["other"] += 1
        
        return {
            "company": self.company.name,
            "cin": self.company.cin,
            "total_contexts": len(self.contexts) if self._contexts_generated else 0,
            "dimensional_contexts": len([c for c in self.contexts if c.is_dimensional()]) if self._contexts_generated else 0,
            "total_facts": len(all_facts),
            "facts_by_namespace": namespace_counts,
            "facts_by_period": context_type_counts,
            "total_units": len(self.units)
        }


# =============================================================================
# CONVENIENCE FUNCTIONS
# =============================================================================

def generate_xbrl(
    config_path: Union[str, Path],
    excel_path: Union[str, Path],
    output_path: Union[str, Path],
    taxonomy_url: str = DEFAULT_TAXONOMY_URL,
    validate: bool = True
) -> GenerationResult:
    """
    One-shot function to generate XBRL from config and data files.
    
    Args:
        config_path: Path to company configuration JSON
        excel_path: Path to financial data Excel file
        output_path: Path to save the XBRL output
        taxonomy_url: Taxonomy schema URL
        validate: Whether to validate before generating
    
    Returns:
        GenerationResult with status and details
    """
    generator = XBRLGenerator(config_path, taxonomy_url=taxonomy_url)
    generator.load_financial_data(excel_path)
    return generator.generate(output_path, validate_first=validate)


def generate_xbrl_from_dict(
    company_data: Dict,
    financial_data: List[Dict],
    output_path: Union[str, Path] = None,
    taxonomy_url: str = DEFAULT_TAXONOMY_URL
) -> GenerationResult:
    """
    Generate XBRL from dictionary inputs.
    
    Args:
        company_data: Company configuration as dictionary
        financial_data: List of financial data dictionaries
        output_path: Path to save output (optional)
        taxonomy_url: Taxonomy schema URL
    
    Returns:
        GenerationResult with status and content
    """
    generator = XBRLGenerator(company_data, taxonomy_url=taxonomy_url)
    
    # Convert dict data to FinancialDataRow objects
    data_rows = [
        FinancialDataRow(
            xbrl_element=d.get("element", ""),
            description=d.get("description", ""),
            cy_value=d.get("cy_value"),
            py_value=d.get("py_value"),
            period_type=d.get("period_type", "instant"),
            unit=d.get("unit", "INR")
        )
        for d in financial_data
    ]
    
    generator.load_data_rows(data_rows)
    return generator.generate(output_path)

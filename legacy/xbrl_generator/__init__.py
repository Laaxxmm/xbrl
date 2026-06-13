"""
XBRL Generator for Indian C&I Taxonomy 2016

A comprehensive, reusable framework for generating MCA-compliant XBRL
instance documents for any company.

Basic Usage:
    from xbrl_generator import XBRLGenerator
    
    generator = XBRLGenerator("company_config.json")
    generator.load_financial_data("financials.xlsx")
    result = generator.generate("output.xml")
    
    if result.success:
        print(f"Generated {result.fact_count} facts")

Features:
- Configuration-driven (works for any company)
- Data-driven via Excel templates
- Compliant with Indian C&I Taxonomy 2016
- Built-in validation against business rules
- Extensible mapping system
- CLI and Python API interfaces
"""

__version__ = "1.0.0"
__author__ = "XBRL Generator Team"

# Main classes
from .generator import (
    XBRLGenerator,
    GenerationResult,
    generate_xbrl,
    generate_xbrl_from_dict,
)

# Models
from .models import (
    CompanyConfig,
    Address,
    Director,
    Shareholder,
    Auditor,
    ReportingPeriod,
    XBRLContext,
    XBRLFact,
    XBRLUnit,
    DimensionMember,
    PeriodType,
    FactType,
)

# Parsers
from .parsers import (
    ConfigParser,
    ExcelParser,
    FinancialDataRow,
    create_config_template,
    create_excel_template,
)

# Mappers
from .mappers import (
    ElementMapper,
    DimensionMapper,
)

# Generators
from .generators import (
    ContextGenerator,
    FactGenerator,
    XMLBuilder,
)

# Validators
from .validators import (
    BusinessRulesValidator,
    ValidationError,
    Severity,
    validate_facts,
)

# Configuration
from .config import (
    NAMESPACES,
    DEFAULT_TAXONOMY_URL,
    CIN_SCHEME,
)

__all__ = [
    # Version
    "__version__",
    
    # Main classes
    "XBRLGenerator",
    "GenerationResult",
    "generate_xbrl",
    "generate_xbrl_from_dict",
    
    # Models
    "CompanyConfig",
    "Address",
    "Director",
    "Shareholder",
    "Auditor",
    "ReportingPeriod",
    "XBRLContext",
    "XBRLFact",
    "XBRLUnit",
    "DimensionMember",
    "PeriodType",
    "FactType",
    
    # Parsers
    "ConfigParser",
    "ExcelParser",
    "FinancialDataRow",
    "create_config_template",
    "create_excel_template",
    
    # Mappers
    "ElementMapper",
    "DimensionMapper",
    
    # Generators
    "ContextGenerator",
    "FactGenerator",
    "XMLBuilder",
    
    # Validators
    "BusinessRulesValidator",
    "ValidationError",
    "Severity",
    "validate_facts",
    
    # Configuration
    "NAMESPACES",
    "DEFAULT_TAXONOMY_URL",
    "CIN_SCHEME",
]

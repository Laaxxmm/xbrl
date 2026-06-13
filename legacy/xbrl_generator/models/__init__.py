"""Models module for XBRL Generator."""

from .company import (
    Address,
    Director,
    Shareholder,
    Auditor,
    ReportingPeriod,
    ShareCapitalConfig,
    RelatedParty,
    PrincipalBusiness,
    CompanyConfig,
    create_company_config_from_dict,
    create_sample_company_config,
)

from .context import (
    PeriodType,
    ContextPeriod,
    DimensionMember,
    XBRLContext,
    create_base_contexts,
    create_dimensional_context,
    create_typed_dimension_context,
)

from .fact import (
    FactType,
    XBRLFact,
    TextBlockFact,
    create_monetary_fact,
    create_shares_fact,
    create_per_share_fact,
    create_pure_fact,
    create_boolean_fact,
    create_text_fact,
    create_date_fact,
    create_text_block_fact,
    create_nil_fact,
)

from .unit import (
    XBRLUnit,
    get_standard_units,
    get_unit_for_type,
    get_decimals_for_type,
)

__all__ = [
    # Company models
    "Address",
    "Director",
    "Shareholder",
    "Auditor",
    "ReportingPeriod",
    "ShareCapitalConfig",
    "RelatedParty",
    "PrincipalBusiness",
    "CompanyConfig",
    "create_company_config_from_dict",
    "create_sample_company_config",
    
    # Context models
    "PeriodType",
    "ContextPeriod",
    "DimensionMember",
    "XBRLContext",
    "create_base_contexts",
    "create_dimensional_context",
    "create_typed_dimension_context",
    
    # Fact models
    "FactType",
    "XBRLFact",
    "TextBlockFact",
    "create_monetary_fact",
    "create_shares_fact",
    "create_per_share_fact",
    "create_pure_fact",
    "create_boolean_fact",
    "create_text_fact",
    "create_date_fact",
    "create_text_block_fact",
    "create_nil_fact",
    
    # Unit models
    "XBRLUnit",
    "get_standard_units",
    "get_unit_for_type",
    "get_decimals_for_type",
]

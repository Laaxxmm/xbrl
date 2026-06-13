"""
Tests for XBRL Generator

Run with: pytest tests/test_generator.py -v
"""

import pytest
import json
from datetime import date
from pathlib import Path
from decimal import Decimal

# Import from package
import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from xbrl_generator.models.company import (
    CompanyConfig, Address, Director, Shareholder, Auditor,
    ReportingPeriod, ShareCapitalConfig, create_sample_company_config
)
from xbrl_generator.models.context import (
    XBRLContext, PeriodType, DimensionMember,
    create_base_contexts, create_dimensional_context
)
from xbrl_generator.models.fact import (
    XBRLFact, FactType,
    create_monetary_fact, create_shares_fact, create_text_fact
)
from xbrl_generator.models.unit import XBRLUnit, get_standard_units
from xbrl_generator.parsers.config_parser import ConfigParser
from xbrl_generator.parsers.excel_parser import FinancialDataRow
from xbrl_generator.mappers.element_mapper import ElementMapper
from xbrl_generator.mappers.dimension_mapper import DimensionMapper
from xbrl_generator.generators.context_generator import ContextGenerator
from xbrl_generator.generators.fact_generator import FactGenerator
from xbrl_generator.generators.xml_builder import XMLBuilder
from xbrl_generator.validators.business_rules import BusinessRulesValidator, Severity
from xbrl_generator.generator import XBRLGenerator


class TestCompanyModel:
    """Tests for company configuration models."""
    
    def test_address_to_full(self):
        addr = Address(
            line1="123 Main St",
            city="Bengaluru",
            state="Karnataka",
            pincode="560001"
        )
        full = addr.to_full_address()
        assert "123 Main St" in full
        assert "Bengaluru" in full
        assert "Karnataka" in full
    
    def test_director_din_validation(self):
        # Valid DIN
        director = Director(
            din="12345678",
            name="Test Director",
            date_of_appointment=date(2021, 1, 1)
        )
        assert director.din == "12345678"
        
        # Invalid DIN should raise
        with pytest.raises(ValueError):
            Director(
                din="1234567",  # Only 7 digits
                name="Test",
                date_of_appointment=date(2021, 1, 1)
            )
    
    def test_sample_company_config(self):
        config = create_sample_company_config()
        assert config.cin == "U51909KA2021PTC153732"
        assert "SAMPLE" in config.name
        assert len(config.directors) >= 1


class TestContextModel:
    """Tests for XBRL context models."""
    
    def test_base_contexts(self):
        contexts = create_base_contexts(
            cin="U12345KA2020PTC000000",
            cy_start=date(2024, 4, 1),
            cy_end=date(2025, 3, 31),
            py_start=date(2023, 4, 1),
            py_end=date(2024, 3, 31),
            ppy_end=date(2023, 3, 31)
        )
        
        assert len(contexts) == 5
        
        # Check context IDs
        ids = {c.id for c in contexts}
        assert ids == {"D_CY", "I_CY", "D_PY", "I_PY", "I_PPY"}
    
    def test_dimensional_context(self):
        base = XBRLContext(
            id="I_CY",
            entity_identifier="U12345KA2020PTC000000",
            period_type=PeriodType.INSTANT,
            instant_date=date(2025, 3, 31)
        )
        
        dims = [DimensionMember(
            axis="in-gaap:ClassesOfShareCapitalAxis",
            member="in-gaap:EquityShares1Member"
        )]
        
        dim_ctx = create_dimensional_context(base, dims, "EquityMember")
        
        assert dim_ctx.id == "I_CY_EquityMember"
        assert len(dim_ctx.dimensions) == 1
        assert dim_ctx.is_dimensional()
    
    def test_context_to_xml(self):
        ctx = XBRLContext(
            id="I_CY",
            entity_identifier="U12345KA2020PTC000000",
            period_type=PeriodType.INSTANT,
            instant_date=date(2025, 3, 31)
        )
        
        xml = ctx.to_xml()
        assert xml is not None
        assert xml.get("id") == "I_CY"


class TestFactModel:
    """Tests for XBRL fact models."""
    
    def test_monetary_fact(self):
        fact = create_monetary_fact(
            element="in-gaap:ShareCapital",
            context_ref="I_CY",
            value=5100000
        )
        
        assert fact.element == "in-gaap:ShareCapital"
        assert fact.context_ref == "I_CY"
        assert fact.value == 5100000
        assert fact.unit_ref == "INR"
    
    def test_shares_fact(self):
        fact = create_shares_fact(
            element="in-gaap:NumberOfSharesIssued",
            context_ref="I_CY",
            value=510000
        )
        
        assert fact.unit_ref == "shares"
        assert fact.decimals == "INF"
    
    def test_fact_to_xml(self):
        fact = create_monetary_fact(
            element="in-gaap:ShareCapital",
            context_ref="I_CY",
            value=5100000
        )
        
        xml = fact.to_xml()
        assert xml is not None
        assert xml.get("contextRef") == "I_CY"
        assert xml.get("unitRef") == "INR"


class TestElementMapper:
    """Tests for element mapping."""
    
    def test_direct_mapping(self):
        mapper = ElementMapper()
        
        mapping = mapper.map_element("ShareCapital")
        assert mapping is not None
        assert mapping.element == "ShareCapital"
        assert mapping.namespace == "in-gaap"
    
    def test_pattern_mapping(self):
        mapper = ElementMapper()
        
        mapping = mapper.map_element("share capital")
        assert mapping is not None
        assert mapping.element == "ShareCapital"
    
    def test_get_element_name(self):
        mapper = ElementMapper()
        
        name = mapper.get_element_name("reserves and surplus")
        assert name == "in-gaap:ReservesAndSurplus"


class TestDimensionMapper:
    """Tests for dimension mapping."""
    
    def test_share_capital_dimensions(self):
        mapper = DimensionMapper()
        
        dims = mapper.create_dimension_members(
            "share_capital",
            {"share_type": "equity"}
        )
        
        assert len(dims) == 1
        assert "ClassesOfShareCapitalAxis" in dims[0].axis
    
    def test_ppe_dimensions(self):
        mapper = DimensionMapper()
        
        dims = mapper.get_ppe_dimensions(
            asset_class="plant_equipment",
            ownership="owned",
            value_type="gross"
        )
        
        assert len(dims) == 3
    
    def test_borrowing_dimensions(self):
        mapper = DimensionMapper()
        
        dims = mapper.get_borrowing_dimensions(
            time_period="long_term",
            borrowing_type="from_directors",
            security="unsecured"
        )
        
        assert len(dims) == 3


class TestContextGenerator:
    """Tests for context generation."""
    
    def test_generate_all(self):
        config = create_sample_company_config()
        generator = ContextGenerator(config)
        
        contexts = generator.generate_all()
        
        # Should have at least base contexts
        assert len(contexts) >= 5
        
        # Check for base contexts
        ids = {c.id for c in contexts}
        assert "D_CY" in ids
        assert "I_CY" in ids


class TestFactGenerator:
    """Tests for fact generation."""
    
    def test_generate_company_facts(self):
        config = create_sample_company_config()
        generator = FactGenerator(config)
        
        facts = generator.generate_company_facts()
        
        assert len(facts) > 0
        
        # Check for CIN fact
        cin_facts = [f for f in facts if "CorporateIdentificationNumber" in f.element]
        assert len(cin_facts) == 1
    
    def test_generate_from_data_rows(self):
        config = create_sample_company_config()
        generator = FactGenerator(config)
        
        rows = [
            FinancialDataRow(
                xbrl_element="in-gaap:ShareCapital",
                description="Share capital",
                cy_value=5100000,
                py_value=5100000,
                period_type="instant",
                unit="INR"
            )
        ]
        
        facts = generator.generate_from_data_rows(rows)
        
        assert len(facts) >= 1


class TestXMLBuilder:
    """Tests for XML building."""
    
    def test_build_simple_document(self):
        builder = XMLBuilder()
        
        # Add context
        ctx = XBRLContext(
            id="I_CY",
            entity_identifier="U12345KA2020PTC000000",
            period_type=PeriodType.INSTANT,
            instant_date=date(2025, 3, 31)
        )
        builder.set_contexts([ctx])
        
        # Add fact
        fact = create_monetary_fact(
            element="in-gaap:ShareCapital",
            context_ref="I_CY",
            value=5100000
        )
        builder.set_facts([fact])
        
        # Build
        xml_str = builder.to_string()
        
        assert "xbrli:xbrl" in xml_str or "xbrl" in xml_str
        assert "I_CY" in xml_str


class TestBusinessRulesValidator:
    """Tests for validation."""
    
    def test_mandatory_elements(self):
        facts = []  # Empty facts - should fail mandatory check
        
        validator = BusinessRulesValidator(facts)
        errors = validator.validate_all()
        
        # Should have missing mandatory element errors
        mandatory_errors = [e for e in errors if e.code == "MANDATORY_MISSING"]
        assert len(mandatory_errors) > 0
    
    def test_balance_equation(self):
        facts = [
            create_monetary_fact("in-gaap:Assets", "I_CY", 100),
            create_monetary_fact("in-gaap:EquityAndLiabilities", "I_CY", 100),
        ]
        
        validator = BusinessRulesValidator(facts)
        errors = validator.validate_all()
        
        # Balance should be correct
        balance_errors = [e for e in errors if "BALANCE" in e.code]
        assert len(balance_errors) == 0


class TestXBRLGenerator:
    """Integration tests for the main generator."""
    
    def test_basic_generation(self):
        config = create_sample_company_config()
        generator = XBRLGenerator(config)
        
        generator.generate_contexts()
        generator.generate_company_facts()
        
        result = generator.generate(validate_first=False)
        
        assert result.success
        assert result.context_count > 0
        assert result.fact_count > 0
        assert result.xml_content is not None
    
    def test_statistics(self):
        config = create_sample_company_config()
        generator = XBRLGenerator(config)
        
        generator.generate_contexts()
        generator.generate_company_facts()
        
        stats = generator.get_statistics()
        
        assert "company" in stats
        assert "total_contexts" in stats
        assert "total_facts" in stats


# Run tests if executed directly
if __name__ == "__main__":
    pytest.main([__file__, "-v"])

"""
Fact Generator

Generates XBRL facts from parsed financial data.
Handles context and unit assignment, element mapping, and value formatting.
"""

from typing import List, Dict, Optional, Union, Any
from decimal import Decimal

from ..models.company import CompanyConfig
from ..models.fact import (
    XBRLFact, FactType,
    create_monetary_fact, create_shares_fact, create_per_share_fact,
    create_pure_fact, create_boolean_fact, create_text_fact,
    create_text_block_fact, create_nil_fact
)
from ..parsers.excel_parser import FinancialDataRow
from ..mappers.element_mapper import ElementMapper


class FactGenerator:
    """
    Generates XBRL facts from financial data.
    
    Handles:
    - Element name resolution
    - Context assignment (CY/PY/PPY, dimensional)
    - Unit assignment
    - Decimal precision
    - Nil value handling
    """
    
    def __init__(
        self,
        company_config: CompanyConfig,
        element_mapper: ElementMapper = None,
        context_map: Dict[str, str] = None
    ):
        self.company = company_config
        self.element_mapper = element_mapper or ElementMapper()
        self.context_map = context_map or {}
        self.facts: List[XBRLFact] = []
    
    def generate_from_data_rows(
        self,
        data_rows: List[FinancialDataRow],
        include_py: bool = True,
        include_ppy: bool = False
    ) -> List[XBRLFact]:
        """
        Generate facts from parsed data rows.
        
        Args:
            data_rows: List of FinancialDataRow from Excel parser
            include_py: Include previous year facts
            include_ppy: Include previous-previous year facts (for opening balances)
        
        Returns:
            List of XBRLFact objects
        """
        facts = []
        
        for row in data_rows:
            # Skip if no element mapping
            if not row.xbrl_element:
                continue
            
            # Resolve element name
            element = self._resolve_element(row.xbrl_element, row.description)
            if not element:
                continue
            
            # Determine period type and contexts
            period_type = row.period_type.lower()
            
            # Generate facts for each period
            if row.cy_value is not None:
                cy_context = self._get_context_id(period_type, "CY", row.dimension_info)
                cy_fact = self._create_fact(element, cy_context, row.cy_value, row.unit)
                if cy_fact:
                    facts.append(cy_fact)
            
            if include_py and row.py_value is not None:
                py_context = self._get_context_id(period_type, "PY", row.dimension_info)
                py_fact = self._create_fact(element, py_context, row.py_value, row.unit)
                if py_fact:
                    facts.append(py_fact)
            
            if include_ppy and row.ppy_value is not None:
                ppy_context = self._get_context_id("instant", "PPY", row.dimension_info)
                ppy_fact = self._create_fact(element, ppy_context, row.ppy_value, row.unit)
                if ppy_fact:
                    facts.append(ppy_fact)
        
        self.facts.extend(facts)
        return facts
    
    def _resolve_element(self, element: str, description: str = "") -> Optional[str]:
        """Resolve element name from input or description."""
        # If already has namespace prefix, use as-is
        if ":" in element:
            return element
        
        # Try to map from element mapper
        mapping = self.element_mapper.map_element(element)
        if mapping:
            return mapping.get_full_element()
        
        # Try description
        if description:
            mapping = self.element_mapper.map_element(description)
            if mapping:
                return mapping.get_full_element()
        
        # If element looks like a valid XBRL element name, assume in-gaap
        if element and element[0].isupper():
            return f"in-gaap:{element}"
        
        return None
    
    def _get_context_id(
        self,
        period_type: str,
        year: str,  # CY, PY, or PPY
        dimension_info: Dict = None
    ) -> str:
        """
        Get the appropriate context ID.
        
        Args:
            period_type: 'instant' or 'duration'
            year: 'CY', 'PY', or 'PPY'
            dimension_info: Optional dimensional context info
        
        Returns:
            Context ID string
        """
        # Base context
        prefix = "I" if period_type == "instant" else "D"
        base_context = f"{prefix}_{year}"
        
        # Check for custom context mapping
        if dimension_info:
            dim_key = str(dimension_info)
            if dim_key in self.context_map:
                return self.context_map[dim_key]
        
        return base_context
    
    def _create_fact(
        self,
        element: str,
        context_ref: str,
        value: Any,
        unit: str
    ) -> Optional[XBRLFact]:
        """Create an appropriate fact based on value type and unit."""
        if value is None:
            return None
        
        unit_lower = unit.lower() if unit else "inr"
        
        # Boolean values
        if isinstance(value, bool):
            return create_boolean_fact(element, context_ref, value)
        
        # Numeric values
        if isinstance(value, (int, float, Decimal)):
            if unit_lower == "shares":
                return create_shares_fact(element, context_ref, int(value))
            elif unit_lower in ["inrpershare", "inr/share", "per_share"]:
                return create_per_share_fact(element, context_ref, value)
            elif unit_lower in ["pure", "percentage", "ratio", "%"]:
                return create_pure_fact(element, context_ref, value)
            else:
                return create_monetary_fact(element, context_ref, value)
        
        # String values
        if isinstance(value, str):
            return create_text_fact(element, context_ref, value)
        
        return None
    
    def generate_company_facts(self) -> List[XBRLFact]:
        """
        Generate facts from company configuration.
        
        Includes:
        - Company identification (CIN, name, etc.)
        - Director information
        - Auditor information
        - Share capital configuration
        """
        facts = []
        c = self.company
        
        # Company identification - Duration CY context
        facts.append(create_text_fact(
            "in-ca:CorporateIdentityNumber", "D_CY", c.cin
        ))
        facts.append(create_text_fact(
            "in-ca:NameOfCompany", "D_CY", c.name
        ))
        facts.append(create_text_fact(
            "in-ca:RegistrationDate", "D_CY", c.incorporation_date.isoformat()
        ))
        facts.append(create_text_fact(
            "in-ca:TypeOfCompany", "D_CY", c.company_type
        ))
        facts.append(create_text_fact(
            "in-ca:CategoryOrSubcategoryOfCompany", "D_CY", c.category
        ))
        facts.append(create_text_fact(
            "in-ca:ClassOfCompany", "D_CY", c.class_of_company
        ))
        facts.append(create_text_fact(
            "in-ca:RegistrarOfCompanies", "D_CY", c.roc
        ))
        
        # Address
        facts.append(create_text_fact(
            "in-ca:AddressOfRegisteredOfficeOfCompany", "D_CY",
            c.registered_address.to_full_address()
        ))
        
        # Contact
        if c.email:
            facts.append(create_text_fact(
                "in-ca:EmailAddressOfCompany", "D_CY", c.email
            ))
        if c.phone:
            facts.append(create_text_fact(
                "in-ca:TelephoneNumberOfCompany", "D_CY", c.phone
            ))
        
        # AGM date
        if c.agm_date:
            facts.append(create_text_fact(
                "in-ca:DateOfAGM", "D_CY", c.agm_date.isoformat()
            ))
        
        # Boolean flags
        facts.append(create_boolean_fact(
            "in-ca:WhetherCompanyIsListedCompany", "D_CY", c.is_listed
        ))
        
        # Reporting period dates
        facts.append(create_text_fact(
            "in-ca:DateOfStartOfReportingPeriod", "D_CY",
            c.reporting_period.cy_start.isoformat()
        ))
        facts.append(create_text_fact(
            "in-ca:DateOfEndOfReportingPeriod", "D_CY",
            c.reporting_period.cy_end.isoformat()
        ))
        
        # Additional mandatory company info
        facts.append(create_text_fact("in-ca:NatureOfReportStandaloneConsolidated", "D_CY", "Standalone"))
        facts.append(create_text_fact("in-ca:ContentOfReport", "D_CY", "Financial Statements"))
        facts.append(create_text_fact("in-ca:DescriptionOfPresentationCurrency", "D_CY", "INR"))
        facts.append(create_text_fact("in-ca:LevelOfRoundingUsedInFinancialStatements", "D_CY", "Actual"))
        facts.append(create_text_fact("in-ca:TypeOfIndustry", "D_CY", "Commercial and Industrial"))
        facts.append(create_text_fact("in-ca:PeriodCoveredByFinancialStatements", "D_CY", "12 Months"))
        facts.append(create_text_fact("in-ca:TypeOfCashFlowStatement", "D_CY", "Indirect Method"))

        # Board meeting date (use audit report date as proxy)
        if c.auditor and c.auditor.audit_report_date:
            facts.append(create_text_fact("in-ca:DateOfBoardMeetingWhenFinalAccountsWereApproved", "D_CY",
                                          c.auditor.audit_report_date.isoformat()))
            facts.append(create_text_fact("in-ca:DateOfBoardOfDirectorsMeetingInWhichBoardReportReferredToUnderSection134WasApproved", "D_CY",
                                          c.auditor.audit_report_date.isoformat()))

        # Auditor qualification
        facts.append(create_text_fact("in-ca:AuditorsQualificationsReservationsOrAdverseRemarksInAuditorsReport", "D_CY", "UNQUALIFIED"))

        # Boolean flags
        facts.append(create_boolean_fact("in-ca:WhetherAuditorsReportHasBeenQualifiedOrHasAnyReservationsOrContainsAdverseRemarks", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompaniesAuditorsReportOrderIsApplicableOnCompany", "D_CY", True))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasSubsidiaryCompanies", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyIsSubsidiaryCompany", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasSubsidiaryCompaniesWhichAreYetToCommenceOperations", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasSubsidiaryCompaniesLiquidatedOrSoldDuringYear", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasAssociatesWhichAreYetToCommenceOperations", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasJointVenturesWhichAreYetToCommenceOperations", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasJointVenturesLiquidatedOrSoldDuringYear", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherSecretarialAuditReportIsApplicableOnCompany", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherSecretarialAuditReportHasBeenQualifiedOrHasAnyObservationOrOtherRemarks", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherMoneyRaisedFromPublicOfferingDuringYear", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherMaintenanceOfCostRecordsByCompanyHasBeenMandatedUnderCompaniesCostRecordsAndAuditRules2014", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyIsMaintainingBooksOfAccountAndOtherRelevantBooksAndPapersInElectronicForm", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherCompanyHasPublishedSustainabilityReportForTheFinancialYear", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherThereAreContractsArrangementsTransactionsNotAtArmsLengthBasis", "D_CY", False))
        facts.append(create_boolean_fact("in-ca:WhetherThereAreMaterialContractsArrangementsTransactionsAtArmsLengthBasis", "D_CY", False))

        # Share issuance zeroes
        for elem in [
            "in-ca:NumberOfSharesBoughtBack", "in-ca:NumberOfSharesIssuedAsBonusShares",
            "in-ca:NumberOfSharesIssuedInPublicOffering", "in-ca:NumberOfSharesIssuedUnderEmployeeStockOptionPlan",
            "in-ca:NumberOfSharesIssuedUnderSchemeOfAmalgamation", "in-ca:NumberOfSharesIssuedAsOtherPreferentialAllotment",
            "in-ca:NumberOfSharesAllottedForContractsWithoutPaymentReceivedInCash",
            "in-ca:NumberOfOtherIssuesOfShares", "in-ca:NumberOfOtherIssueOfSharesArisingOutOfConversionOfSecurities",
            "in-ca:NumberOfWarrantsIssuedDuringPeriodINR", "in-ca:NumberOfWarrantsIssuedDuringPeriodInForeignCurrency",
            "in-ca:NumberOfWarrantsConvertedIntoEquitySharesDuringPeriod",
            "in-ca:NumberOfWarrantsConvertedIntoPreferenceSharesDuringPeriod",
            "in-ca:NumberOfWarrantsConvertedIntoDebenturesDuringPeriod",
            "in-ca:OtherDecreaseInNumberOfShares",
            "in-ca:NumberOfSharesIssuedInOtherPrivatePlacement",
            "in-ca:NumberOfSharesIssuedInPrivatePlacementArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
            "in-ca:NumberOfSharesIssuedAsPreferentialAllotmentArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
            "in-ca:NumberOfPersonShareApplicationMoneyReceivedDuringYear",
            "in-ca:NumberOfPersonShareApplicationMoneyPaidDuringYear",
        ]:
            facts.append(create_shares_fact(elem, "D_CY", 0))

        for elem in [
            "in-ca:ShareApplicationMoneyReceivedDuringYear",
            "in-ca:ShareApplicationMoneyPaidDuringYear",
            "in-ca:AmountOfShareApplicationMoneyReceivedBackDuringYear",
            "in-ca:AmountOfShareApplicationMoneyRepaidReturnedBackDuringYear",
            "in-ca:BadDebtsOfRelatedPartiesAsPerAS18",
            "in-ca:GrossValueOfTransactionWithRelatedPartiesAsPerAS18",
        ]:
            facts.append(create_monetary_fact(elem, "D_CY", 0))
            facts.append(create_monetary_fact(elem, "D_PY", 0))

        # I_PPY facts
        total_shares_py = sum(
            (s.shares_held_py or 0) for s in c.shareholders
        ) if c.shareholders else 0
        face_value = 10
        sc_py = total_shares_py * face_value

        facts.append(create_pure_fact("in-gaap:EquityShareWarrants", "I_PPY", 0))
        facts.append(create_monetary_fact("in-gaap:ShareCapital", "I_PPY", sc_py))
        facts.append(create_shares_fact("in-gaap:NumberOfSharesOutstanding", "I_PPY", total_shares_py))
        facts.append(create_monetary_fact("in-gaap:TangibleAssets", "I_PPY", 0))

        self.facts.extend(facts)
        return facts

    def generate_director_facts(self) -> List[XBRLFact]:
        """Generate facts for each director."""
        facts = []
        
        for i, director in enumerate(self.company.directors, 1):
            context = f"D_CY_Director_{i}"
            
            facts.append(create_text_fact(
                "in-ca:DirectorIdentificationNumberOfDirector", context, director.din
            ))
            facts.append(create_text_fact(
                "in-ca:FirstNameOfDirector", context, director.name
            ))
            facts.append(create_text_fact(
                "in-ca:DesignationOfDirector", context, director.designation
            ))
            facts.append(create_text_fact(
                "in-ca:DateOfAppointmentOfDirector", context,
                director.date_of_appointment.isoformat()
            ))
            
            if director.date_of_cessation:
                facts.append(create_text_fact(
                    "in-ca:DateOfCessationOfDirector", context,
                    director.date_of_cessation.isoformat()
                ))
        
        self.facts.extend(facts)
        return facts
    
    def generate_auditor_facts(self) -> List[XBRLFact]:
        """Generate facts for auditor information."""
        if not self.company.auditor:
            return []
        
        facts = []
        auditor = self.company.auditor
        context = "D_CY_Auditor_1"
        
        facts.append(create_text_fact(
            "in-ca:NameOfAuditFirm", context, auditor.firm_name
        ))
        facts.append(create_text_fact(
            "in-ca:FirmsRegistrationNumberOfAuditFirm", context, auditor.firm_registration_number
        ))
        facts.append(create_text_fact(
            "in-ca:NameOfAuditorSigningReport", context, auditor.auditor_name
        ))
        facts.append(create_text_fact(
            "in-ca:MembershipNumberOfAuditor", context, auditor.membership_number
        ))
        facts.append(create_text_fact(
            "in-ca:AddressOfAuditors", context, auditor.address
        ))
        facts.append(create_text_fact(
            "in-ca:DateOfSigningAuditReportByAuditors", context, auditor.audit_report_date.isoformat()
        ))
        
        self.facts.extend(facts)
        return facts
    
    def generate_shareholder_facts(self) -> List[XBRLFact]:
        """Generate facts for shareholder-wise breakup."""
        facts = []
        
        for i, shareholder in enumerate(self.company.shareholders, 1):
            cy_context = f"D_CY_Shareholder{i}Member"
            py_context = f"D_PY_Shareholder{i}Member"
            
            # Current year
            facts.append(create_text_fact(
                "in-gaap:NameOfShareholder", cy_context, shareholder.name
            ))
            facts.append(create_shares_fact(
                "in-ca:NumberOfSharesHeld", cy_context, shareholder.shares_held_cy
            ))
            facts.append(create_pure_fact(
                "in-gaap:PercentageOfShareholdingInCompany", cy_context,
                shareholder.percentage_cy
            ))
            
            # Previous year
            if shareholder.shares_held_py:
                facts.append(create_text_fact(
                    "in-gaap:NameOfShareholder", py_context, shareholder.name
                ))
                facts.append(create_shares_fact(
                    "in-ca:NumberOfSharesHeld", py_context, shareholder.shares_held_py
                ))
                facts.append(create_pure_fact(
                    "in-gaap:PercentageOfShareholdingInCompany", py_context,
                    shareholder.percentage_py
                ))
        
        self.facts.extend(facts)
        return facts
    
    def generate_related_party_facts(self) -> List[XBRLFact]:
        """Generate facts for related party transactions."""
        facts = []
        
        for i, rp in enumerate(self.company.related_parties, 1):
            context = f"D_CY_RelatedParty_{i}"
            
            facts.append(create_text_fact(
                "in-gaap:NameOfRelatedParty", context, rp.name
            ))
            facts.append(create_text_fact(
                "in-gaap:DescriptionOfNatureOfRelatedPartyRelationship", context,
                rp.relationship
            ))
            
            for txn in rp.transactions:
                if "description" in txn:
                    facts.append(create_text_fact(
                        "in-gaap:DescriptionOfNatureOfRelatedPartyTransaction", context,
                        txn["description"]
                    ))
                if "amount" in txn:
                    facts.append(create_monetary_fact(
                        "in-gaap:AmountOfRelatedPartyTransactionsDuringYear", context,
                        txn["amount"]
                    ))
        
        self.facts.extend(facts)
        return facts
    
    def generate_all_company_facts(self) -> List[XBRLFact]:
        """Generate all facts from company configuration."""
        all_facts = []
        all_facts.extend(self.generate_company_facts())
        all_facts.extend(self.generate_director_facts())
        all_facts.extend(self.generate_auditor_facts())
        all_facts.extend(self.generate_shareholder_facts())
        all_facts.extend(self.generate_related_party_facts())
        return all_facts
    
    def get_all_facts(self) -> List[XBRLFact]:
        """Get all generated facts."""
        return self.facts
    
    def get_facts_by_context(self, context_id: str) -> List[XBRLFact]:
        """Get facts for a specific context."""
        return [f for f in self.facts if f.context_ref == context_id]
    
    def get_facts_by_element(self, element: str) -> List[XBRLFact]:
        """Get facts for a specific element."""
        return [f for f in self.facts if f.element == element]
    
    def get_fact_count(self) -> int:
        """Get total number of facts."""
        return len(self.facts)

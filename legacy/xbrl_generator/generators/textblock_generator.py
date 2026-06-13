"""
Text Block Generator for XBRL

Generates mandatory text block facts for MCA XBRL filings.
Text blocks contain HTML-escaped content for disclosures, reports, and policies.
"""

from typing import List, Optional, Dict
from ..models.fact import XBRLFact


def create_text_block_fact(element: str, context_ref: str, content: str) -> XBRLFact:
    """Create a text block fact with HTML-escaped content."""
    # Wrap in <p> tags if not already HTML
    if not content.strip().startswith("&lt;") and not content.strip().startswith("<"):
        escaped = content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        html_content = f"&lt;p&gt; \t{escaped}&lt;/p&gt;"
    else:
        html_content = content

    return XBRLFact(
        element=element,
        context_ref=context_ref,
        value=html_content,
        unit_ref=None,
        decimals=None,
    )


# Mandatory disclosure text blocks that MCA requires
# These are generated with "Not Applicable" / "NA" if no content is provided
MANDATORY_TEXT_BLOCKS_CY_ONLY = [
    # Board of Directors Report disclosures (in-ca namespace)
    "in-ca:DisclosureInBoardOfDirectorsReportExplanatoryTextBlock",
    "in-ca:DisclosureInAuditorsReportExplanatoryTextBlock",
    "in-ca:DisclosureOfChangeInNatureOfBusinessTextBlock",
    "in-ca:DisclosureOfCompaniesWhichHaveBecomeOrCeasedToBeItsSubsidiariesJointVenturesOrAssociateCompaniesDuringYearTextBlock",
    "in-ca:DetailsRelatingToDepositsCoveredUnderChapterVOfCompaniesActTextBlock",
    "in-ca:DetailsOfDepositsWhichAreNotInComplianceWithRequirementsOfChapterVOfCompaniesActTextBlock",
    "in-ca:DetailsOfSignificantAndMaterialOrdersPassedByRegulatorsOrCourtsOrTribunalsImpactingGoingConcernStatusAndCompanysOperationsInFutureTextBlock",
    "in-ca:DetailsOfStatementIndicatingMannerInWhichFormalAnnualEvaluationMadeByBoardOfItsPerformanceAndOfItsCommitteesAndIndividualDirectorsTextBlock",
    "in-ca:DetailsOnPolicyDevelopmentAndImplementationByCompanyOnCorporateSocialResponsibilityInitiativesTakenDuringYearTextBlock",
    "in-ca:DetailsRegardingAdequacyOfInternalFinancialControlsWithReferenceToFinancialStatementsTextBlock",
    "in-ca:DisclosureOfAppointmentAndRemunerationOfManagerialPersonnelsTextBlock",
    "in-ca:DisclosureOfFinancialSummaryOrHighlightsTextBlock",
    "in-ca:DisclosureInSecretarialAuditReportExplanatoryTextBlock",
    "in-ca:DisclosureOfStatementOnDevelopmentAndImplementationOfRiskManagementPolicyTextBlock",
    "in-ca:DisclosureOfSubsidiaryInformationExplanatoryTextBlock",
    "in-ca:DetailsOfDirectorsOrKeyManagerialPersonnelsWhoWereAppointedOrHaveResignedDuringYearTextBlock",
    "in-ca:DisclosureOfKeyManagerialPersonnelsAndDirectorsAndRemunerationToKeyManagerialPersonnelsAndDirectorsExplanatoryTextBlock",
]

# Disclosures needed for both CY and PY
MANDATORY_TEXT_BLOCKS_CY_PY = [
    # Financial statement disclosures (in-gaap namespace)
    "in-gaap:DisclosureOfAccountingPoliciesChangeInAccountingPoliciesAndChangesInEstimatesExplanatoryTextBlock",
    "in-gaap:DisclosureOfGeneralInformationAboutCompanyTextBlock",
    "in-gaap:DisclosureOfAccountingPoliciesExplanatoryTextBlock",
    "in-gaap:ChangesInAccountingEstimateAndAccountingPolicyExplanatoryTextBlock",
    "in-gaap:DisclosureOfEventsOccurringAfterBalanceSheetDateExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnTangibleAssetsExplanatoryTextBlock",
    "in-gaap:DisclosureOfAccountingPolicyOnTangibleAssetsTextBlock",
    "in-gaap:DisclosureOfEmployeeBenefitsExplanatoryTextBlock",
    "in-gaap:DisclosureOfEnterprisesReportableSegmentsExplanatoryTextBlock",
    "in-gaap:DisclosureOfLeasesExplanatoryTextBlock",
    "in-gaap:DisclosureOfImpairmentOfAssetsExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnRelatedPartyExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnGovernmentGrantsExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnBorrowingCostsExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnDiscontinuedOperationsExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnEffectOfChangesInForeignExchangeRatesExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnEmployeeSharebasedPaymentArrangementsExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesPertainingToRealEstateEnterprisesExplanatoryTextBlock",
    "in-gaap:DisclosureOfFinancialInstrumentsExplanatoryTextBlock",
    "in-gaap:DisclosureOfRevenueExplanatoryTextBlock",
    "in-gaap:DisclosureOfRecognisedRevenueFromConstructionContractsExplanatoryTextBlock",
    "in-gaap:DisclosureOfEarningsPerShareExplanatoryTextBlock",
    "in-gaap:AccountingPolicyForDeterminationOfCarryingAmountOfInvestmentsTextBlock",
    "in-gaap:DisclosureOfCorporateSocialResponsibilityExplanatoryTextBlock",
]

# CY-only disclosures that only appear once
MANDATORY_TEXT_BLOCKS_CY_SINGLE = [
    "in-gaap:DisclosureOfNotesOnAmalgamationsExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnInvestmentInAssociatesExplanatoryTextBlock",
    "in-gaap:DisclosureOfNotesOnInterestsInJointVenturesExplanatoryTextBlock",
]


class TextBlockGenerator:
    """Generates text block facts for XBRL filing."""

    def __init__(self):
        self.facts: List[XBRLFact] = []
        self.custom_content: Dict[str, str] = {}

    def set_content(self, element: str, content: str):
        """Set custom content for a specific text block element."""
        self.custom_content[element] = content

    def set_directors_report(self, content: str):
        """Set Directors Report content (from DOCX)."""
        self.custom_content["in-ca:DisclosureInBoardOfDirectorsReportExplanatoryTextBlock"] = content

    def set_auditors_report(self, content: str):
        """Set Auditors Report content (from DOCX)."""
        self.custom_content["in-ca:DisclosureInAuditorsReportExplanatoryTextBlock"] = content

    def set_accounting_policies(self, content: str):
        """Set Accounting Policies content (from DOCX)."""
        self.custom_content["in-gaap:DisclosureOfAccountingPoliciesExplanatoryTextBlock"] = content
        self.custom_content["in-gaap:DisclosureOfAccountingPoliciesChangeInAccountingPoliciesAndChangesInEstimatesExplanatoryTextBlock"] = content

    def generate_all(self) -> List[XBRLFact]:
        """Generate all text block facts."""
        self.facts = []

        # CY-only text blocks
        for element in MANDATORY_TEXT_BLOCKS_CY_ONLY:
            content = self.custom_content.get(element, "Not Applicable")
            self.facts.append(create_text_block_fact(element, "D_CY", content))

        # CY+PY text blocks
        for element in MANDATORY_TEXT_BLOCKS_CY_PY:
            content = self.custom_content.get(element, "NA")
            self.facts.append(create_text_block_fact(element, "D_CY", content))
            self.facts.append(create_text_block_fact(element, "D_PY", content))

        # CY-only single disclosures
        for element in MANDATORY_TEXT_BLOCKS_CY_SINGLE:
            content = self.custom_content.get(element, "NA")
            self.facts.append(create_text_block_fact(element, "D_CY", content))

        return self.facts

    def get_all_facts(self) -> List[XBRLFact]:
        """Get all generated facts."""
        return self.facts

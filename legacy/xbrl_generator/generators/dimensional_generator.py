"""
Dimensional Fact Generator for XBRL

Generates facts with dimensional contexts for:
- Share Capital breakdown (Equity shares)
- Director signing information
- Auditor details with proper context IDs
- Borrowing breakdowns
- Key Managerial Personnel remuneration
- Principal Products/Services
"""

from typing import List, Dict, Optional
from ..models.fact import XBRLFact
from ..models.company import CompanyConfig


def _text_fact(element: str, context: str, value) -> XBRLFact:
    """Create a text/string fact."""
    return XBRLFact(element=element, context_ref=context, value=str(value),
                    unit_ref=None, decimals=None)


def _monetary_fact(element: str, context: str, value) -> XBRLFact:
    """Create a monetary fact."""
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref="INR", decimals="0")


def _shares_fact(element: str, context: str, value) -> XBRLFact:
    """Create a shares count fact."""
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref="shares", decimals="0")


def _pure_fact(element: str, context: str, value) -> XBRLFact:
    """Create a pure (ratio/percentage) fact."""
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref="pure", decimals="2")


def _per_share_fact(element: str, context: str, value) -> XBRLFact:
    """Create an INR per share fact."""
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref="INRPerShare", decimals="2")


def _bool_fact(element: str, context: str, value: bool) -> XBRLFact:
    """Create a boolean fact."""
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref=None, decimals=None)


class DimensionalFactGenerator:
    """Generates facts on dimensional contexts."""

    def __init__(self, company: CompanyConfig):
        self.company = company
        self.facts: List[XBRLFact] = []
        self.contexts_needed: List[Dict] = []  # Contexts we need to create

    def generate_all(self) -> List[XBRLFact]:
        """Generate all dimensional facts."""
        self.facts = []
        self._generate_share_capital_facts()
        self._generate_tab_share_capital_facts()
        self._generate_director_signing_facts()
        self._generate_auditor_facts()
        self._generate_kmp_facts()
        self._generate_product_service_facts()
        self._generate_shareholder_facts()
        self._generate_tab_shareholder_facts()
        self._generate_tab_reserves_facts()
        self._generate_tab_borrowing_facts()
        self._generate_borrowing_dimensional()
        self._generate_tab_provisions_facts()
        self._generate_tab_loans_facts()
        self._generate_tab_receivables_facts()
        self._generate_tab_inventory_facts()
        self._generate_tab_shareholding_totals()
        self._generate_investment_classification()
        self._generate_subclassification_loans()
        self._generate_tab_caro_facts()
        self._generate_related_party_facts()
        self._generate_material_contracts_facts()
        return self.facts

    def _generate_share_capital_facts(self):
        """Generate Share Capital table (Axis_*_198_EquitySharesMember)."""
        c = self.company

        # Share capital details for Equity Shares
        # Duration contexts (for changes during period)
        d_cy = "Axis_D_CY_198_EquitySharesMember"
        d_py = "Axis_D_PY_198_EquitySharesMember"
        # Instant contexts (for balances)
        i_cy = "Axis_I_CY_198_EquitySharesMember"
        i_py = "Axis_I_PY_198_EquitySharesMember"
        i_ppy = "Axis_I_PPY_198_EquitySharesMember"

        # Get share capital value (from company config or default)
        share_capital_cy = 0
        share_capital_py = 0
        total_shares_cy = 0
        total_shares_py = 0

        for sh in c.shareholders:
            total_shares_cy += sh.shares_held_cy or 0
            total_shares_py += sh.shares_held_py or 0

        # Assume face value of 10 per share if not specified
        face_value = 10
        share_capital_cy = total_shares_cy * face_value
        share_capital_py = total_shares_py * face_value

        # Instant facts - share values
        self.facts.append(_monetary_fact("in-gaap:ValueOfSharesIssued", i_cy, share_capital_cy))
        self.facts.append(_monetary_fact("in-gaap:ValueOfSharesIssued", i_py, share_capital_py))
        self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribedAndFullyPaid", i_cy, share_capital_cy))
        self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribedAndFullyPaid", i_py, share_capital_py))
        self.facts.append(_monetary_fact("in-gaap:ValueOfSharesAuthorised", i_cy, share_capital_cy))
        self.facts.append(_monetary_fact("in-gaap:ValueOfSharesAuthorised", i_py, share_capital_py))

        # Instant facts - share counts
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesIssued", i_cy, total_shares_cy))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesIssued", i_py, total_shares_py))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribedAndFullyPaid", i_cy, total_shares_cy))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribedAndFullyPaid", i_py, total_shares_py))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesAuthorised", i_cy, total_shares_cy))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesAuthorised", i_py, total_shares_py))

        # Duration facts - changes during period
        increase_cy = share_capital_cy - share_capital_py
        increase_py = 0  # Default
        self.facts.append(_monetary_fact("in-gaap:AggregateAmountOfIncreaseInShareCapitalDuringPeriod", d_cy, increase_cy))
        self.facts.append(_monetary_fact("in-gaap:AggregateAmountOfIncreaseInShareCapitalDuringPeriod", d_py, increase_py))

        shares_increase_cy = total_shares_cy - total_shares_py
        self.facts.append(_shares_fact("in-gaap:AggregateNumberOfSharesIssuedDuringPeriod", d_cy, shares_increase_cy))
        self.facts.append(_shares_fact("in-gaap:AggregateNumberOfSharesIssuedDuringPeriod", d_py, 0))

        # Per share value
        self.facts.append(_per_share_fact("in-gaap:NominalValueOfPerEquityShare", d_cy, face_value))
        self.facts.append(_per_share_fact("in-gaap:NominalValueOfPerEquityShare", d_py, face_value))

        # Zero-value items common in filings
        for ctx in [d_cy, d_py]:
            self.facts.append(_monetary_fact("in-gaap:AmountOfOtherIssueArisingOutOfConversionOfSecuritiesDuringPeriod", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:AmountReceivedOnExerciseOfOptions", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ReductionInShareCapitalDuringPeriod", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:AmountOfSharesBoughtBackDuringPeriod", ctx, 0))

        for ctx in [i_cy, i_py]:
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesForfeitedAndReissuedDuringPeriod", ctx, 0))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesProposedToBeIssued", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribedButNotFullyPaid", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesCalled", ctx, share_capital_cy if ctx == i_cy else share_capital_py))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesPaidUp", ctx, share_capital_cy if ctx == i_cy else share_capital_py))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesOutstanding", ctx, total_shares_cy if ctx == i_cy else total_shares_py))

        # Zero-value share issuance details (Axis contexts)
        axis_share_zero_monetary_duration = [
            "in-gaap:AmountOfBonusIssueDuringPeriod",
            "in-gaap:AmountOfEmployeeStockOptionPlanIssuedDuringPeriod",
            "in-gaap:AmountOfIssueAllottedForContractsWithoutPaymentReceivedInCashDuringPeriod",
            "in-gaap:AmountOfIssueUnderSchemeOfAmalgamationDuringPeriod",
            "in-gaap:AmountOfOtherIssuesDuringPeriod",
            "in-gaap:AmountOfOtherPreferentialAllotmentIssueDuringPeriod",
            "in-gaap:AmountOfOtherPrivatePlacementIssueDuringPeriod",
            "in-gaap:AmountOfPreferentialAllotmentIssueArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
            "in-gaap:AmountOfPrivatePlacementIssueArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
            "in-gaap:AmountOfPublicIssueDuringPeriod",
            "in-gaap:AmountOfRightsIssueDuringPeriod",
            "in-gaap:DecreaseInAmountOfSharesBoughtBack",
            "in-gaap:DecreaseInShareCapitalDuringPeriod",
            "in-gaap:OtherDecreaseInAmountOfShares",
        ]
        axis_share_zero_shares_duration = [
            "in-ca:NumberOfSharesBoughtBack",
            "in-ca:NumberOfSharesIssuedAsBonusShares",
            "in-ca:NumberOfSharesIssuedInPublicOffering",
            "in-ca:NumberOfSharesIssuedUnderEmployeeStockOptionPlan",
            "in-ca:NumberOfSharesIssuedUnderSchemeOfAmalgamation",
            "in-ca:NumberOfSharesIssuedAsOtherPreferentialAllotment",
            "in-ca:NumberOfSharesAllottedForContractsWithoutPaymentReceivedInCash",
            "in-ca:NumberOfOtherIssuesOfShares",
            "in-ca:NumberOfOtherIssueOfSharesArisingOutOfConversionOfSecurities",
            "in-ca:OtherDecreaseInNumberOfShares",
            "in-ca:NumberOfSharesIssuedInOtherPrivatePlacement",
            "in-ca:NumberOfSharesIssuedInPrivatePlacementArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
            "in-ca:NumberOfSharesIssuedAsPreferentialAllotmentArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
            "in-ca:NumberOfSharesIssuedAsRights",
            "in-gaap:AggregateNumberOfFullyPaidUpSharesIssuedByWayOfBonusSharesDuringLastFiveYears",
            "in-gaap:AggregateNumberOfFullyPaidUpSharesIssuedPursuantToContractsWithoutPaymentBeingReceivedInCashDuringLastFiveYears",
            "in-gaap:AggregateNumberOfSharesBoughtBackDuringLastFiveYears",
            "in-gaap:DecreaseInNumberOfSharesDuringPeriod",
            "in-gaap:IncreaseDecreaseInNumberOfSharesOutstanding",
        ]

        for ctx in [d_cy, d_py]:
            self.facts.append(_monetary_fact("in-gaap:IncreaseDecreaseInShareCapital", ctx,
                                             increase_cy if ctx == d_cy else increase_py))
            for elem in axis_share_zero_monetary_duration:
                self.facts.append(_monetary_fact(elem, ctx, 0))
            for elem in axis_share_zero_shares_duration:
                self.facts.append(_shares_fact(elem, ctx, 0))
            # Text facts on duration Axis contexts
            self.facts.append(_text_fact("in-gaap:TermsAndConditionsOfSharesPendingAllotment", ctx, ""))
            from .textblock_generator import create_text_block_fact
            self.facts.append(create_text_block_fact("in-gaap:TermsOfSecuritiesConvertibleIntoEquityPreferenceSharesIssuedAlongWithEarliestDateOfConversionInDescendingOrderStartingFromFarthestSuchDateTextBlock", ctx, "NA"))

        # Axis instant contexts - ShareCapital + share values + ApplicationMoney
        for ctx in [i_cy, i_py]:
            sc = share_capital_cy if ctx == i_cy else share_capital_py
            sh = total_shares_cy if ctx == i_cy else total_shares_py
            self.facts.append(_monetary_fact("in-gaap:ShareCapital", ctx, sc))
            self.facts.append(_monetary_fact("in-gaap:SharePremiumForSharesToBeAllotted", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundPrincipal", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundInterestAccrued", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundAndInterestAccruedThereon", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribed", ctx, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribed", ctx, sh))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesPaidUp", ctx, sh))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribedButNotFullyPaid", ctx, 0))
            # Shares held by holding/subsidiary companies
            for elem in [
                "in-gaap:SharesInCompanyHeldByHoldingCompany",
                "in-gaap:SharesInCompanyHeldByUltimateHoldingCompany",
                "in-gaap:SharesInCompanyHeldBySubsidiariesOfItsHoldingCompany",
                "in-gaap:SharesInCompanyHeldBySubsidiariesOfItsUltimateHoldingCompany",
                "in-gaap:SharesInCompanyHeldByAssociatesOfItsHoldingCompany",
                "in-gaap:SharesInCompanyHeldByAssociatesOfItsUltimateHoldingCompany",
                "in-gaap:SharesInCompanyHeldByHoldingCompanyOrUltimateHoldingCompanyOrByItsSubsidiariesOrAssociates",
                "in-gaap:SharesReservedForIssueUnderOptionsAndContractsOrCommitmentsForSaleOfSharesOrDisinvestment",
            ]:
                self.facts.append(_shares_fact(elem, ctx, 0))

        # Axis I_PPY - ShareCapital + NumberOfSharesOutstanding
        self.facts.append(_monetary_fact("in-gaap:ShareCapital", i_ppy, share_capital_py))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesOutstanding", i_ppy, total_shares_py))

    def _generate_director_signing_facts(self):
        """Generate DirectorsSigningFinancialStatementsDomain and BoardReportDomain."""
        directors = self.company.directors
        if not directors:
            return

        for i, director in enumerate(directors, 1):
            # Split name into parts
            name_parts = director.name.strip().split()
            first_name = name_parts[0] if name_parts else ""
            middle_name = " ".join(name_parts[1:-1]) if len(name_parts) > 2 else ""
            last_name = name_parts[-1] if len(name_parts) > 1 else ""

            # Financial Statements signing
            fs_ctx = f"DirectorsSigningFinancialStatementsDomain_D_CY_3365_{i}_{i}"
            self.facts.append(_text_fact("in-ca:FirstNameOfDirector", fs_ctx, first_name))
            if middle_name:
                self.facts.append(_text_fact("in-ca:MiddleNameOfDirector", fs_ctx, middle_name))
            self.facts.append(_text_fact("in-ca:LastNameOfDirector", fs_ctx, last_name))
            self.facts.append(_text_fact("in-ca:DesignationOfDirector", fs_ctx, director.designation))
            self.facts.append(_text_fact("in-ca:DirectorIdentificationNumberOfDirector", fs_ctx, director.din))
            self.facts.append(_text_fact("in-ca:DateOfSigningOfFinancialStatementsByDirector", fs_ctx,
                                         self.company.auditor.audit_report_date.isoformat() if self.company.auditor else ""))

            # Board Report signing
            br_ctx = f"DirectorsSigningBoardReportDomain_D_CY_3124_{i}_{i}"
            self.facts.append(_text_fact("in-ca:FirstNameOfDirector", br_ctx, first_name))
            if middle_name:
                self.facts.append(_text_fact("in-ca:MiddleNameOfDirector", br_ctx, middle_name))
            self.facts.append(_text_fact("in-ca:LastNameOfDirector", br_ctx, last_name))
            self.facts.append(_text_fact("in-ca:DesignationOfDirector", br_ctx, director.designation))
            self.facts.append(_text_fact("in-ca:DirectorIdentificationNumberOfDirector", br_ctx, director.din))
            self.facts.append(_text_fact("in-ca:DateOfSigningBoardReport", br_ctx,
                                         self.company.auditor.audit_report_date.isoformat() if self.company.auditor else ""))

    def _generate_auditor_facts(self):
        """Generate AuditorsDomain facts."""
        auditor = self.company.auditor
        if not auditor:
            return

        ctx = "AuditorsDomain_D_CY_3066_1_1"
        self.facts.append(_text_fact("in-ca:FirmsRegistrationNumberOfAuditFirm", ctx, auditor.firm_registration_number))
        self.facts.append(_text_fact("in-ca:AddressOfAuditors", ctx, auditor.address))
        self.facts.append(_text_fact("in-ca:NameOfAuditFirm", ctx, auditor.firm_name))
        self.facts.append(_text_fact("in-ca:NameOfAuditorSigningReport", ctx, auditor.auditor_name))
        self.facts.append(_text_fact("in-ca:MembershipNumberOfAuditor", ctx, auditor.membership_number))
        self.facts.append(_text_fact("in-ca:CategoryOfAuditor", ctx, "Auditors"))
        self.facts.append(_text_fact("in-ca:DateOfSigningAuditReportByAuditors", ctx,
                                     auditor.audit_report_date.isoformat()))
        self.facts.append(_text_fact("in-ca:DateOfSigningOfBalanceSheetByAuditors", ctx,
                                     auditor.audit_report_date.isoformat()))
        self.facts.append(_text_fact("in-ca:PermanentAccountNumberOfAuditorOrAuditorsFirm", ctx, ""))
        self.facts.append(_text_fact("in-ca:SRNOfFormADT1", ctx, ""))

    def _generate_kmp_facts(self):
        """Generate KeyManagerialPersonnelsAndDirectorsDomain facts."""
        directors = self.company.directors
        if not directors:
            return

        for i, director in enumerate(directors, 1):
            ctx = f"KeyManagerialPersonnelsAndDirectorsDomain_D_CY_3320_{i}_{i}"

            name_parts = director.name.strip().split()
            first_name = name_parts[0] if name_parts else ""
            middle_name = " ".join(name_parts[1:-1]) if len(name_parts) > 2 else ""
            last_name = name_parts[-1] if len(name_parts) > 1 else ""

            # Full name element
            self.facts.append(_text_fact("in-ca:NameOfKeyManagerialPersonnelOrDirector", ctx, director.name))
            self.facts.append(_text_fact("in-ca:DesignationOfKeyManagerialPersonnelOrDirector", ctx, director.designation))
            self.facts.append(_text_fact("in-ca:DirectorIdentificationNumberOfKeyManagerialPersonnelOrDirector", ctx, director.din))
            self.facts.append(_text_fact("in-ca:DateOfBirthOfKeyManagerialPersonnelOrDirector", ctx, ""))
            self.facts.append(_text_fact("in-ca:PermanentAccountNumberOfKeyManagerialPersonnelOrDirector", ctx, ""))
            self.facts.append(_text_fact("in-ca:QualificationOfKeyManagerialPersonnelOrDirector", ctx, ""))
            self.facts.append(_shares_fact("in-ca:SharesHeldByKeyManagerialPersonnelOrDirector", ctx, 0))

            # Remuneration details (zero for small companies)
            self.facts.append(_monetary_fact("in-ca:GrossSalaryToKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:SalaryKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:PerquisitesKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:StockOptionKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:CommissionAsPercentageOfProfitKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:OtherCommissionKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:OtherCompensationKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:KeyManagerialPersonnelOrDirectorRemuneration", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:CeilingAsPerActKeyManagerialPersonnelOrDirectorRemuneration", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:ProfitsInLieuOfSalaryKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:SittingFeesKeyManagerialPersonnelOrDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-ca:SweatEquityKeyManagerialPersonnelOrDirector", ctx, 0))

    def _generate_product_service_facts(self):
        """Generate PrincipalProductOrPrincipalServicesDomain facts."""
        ctx = "PrincipalProductOrPrincipalServicesDomain_D_CY_3003_1_1"

        # Default product/service info
        self.facts.append(_text_fact("in-ca:DescriptionOfProductOrServiceCategory", ctx, "Trading"))
        self.facts.append(_text_fact("in-ca:DescriptionOfProductOrService", ctx, "Trading"))
        self.facts.append(_text_fact("in-ca:ProductOrServiceCategoryITC4DigitCode", ctx, ""))
        self.facts.append(_monetary_fact("in-ca:TurnoverOfProductOrServiceCategory", ctx, 0))
        self.facts.append(_monetary_fact("in-ca:TurnoverOfHighestContributingProductOrService", ctx, 0))
        self.facts.append(_text_fact("in-ca:HighestTurnoverContributingProductOrServiceITC8DigitCode", ctx, ""))
        self.facts.append(_pure_fact("in-ca:PercentageOfTotalTurnoverOfHighestContributingProductOrService", ctx, 100))

    def _generate_shareholder_facts(self):
        """Generate Directors shareholding dimensional facts."""
        shareholders = self.company.shareholders
        if not shareholders:
            return

        # Promoter category shareholding
        for category in ["PromotersMember", "IndianMember"]:
            for period_prefix, ctx_period in [("I_CY", "I_CY"), ("I_PY", "I_PY")]:
                ctx = f"Directors_{ctx_period}_3631_{category}"
                total_shares = sum(s.shares_held_cy if "CY" in ctx_period else (s.shares_held_py or 0)
                                   for s in shareholders)
                self.facts.append(_shares_fact("in-ca:NumberOfSharesHeld", ctx, total_shares))
                self.facts.append(_shares_fact("in-ca:NumberOfPhysicalSharesHeld", ctx, total_shares))
                self.facts.append(_shares_fact("in-ca:NumberOfDematSharesHeld", ctx, 0))
                self.facts.append(_pure_fact("in-ca:PercentageOfTotalSharesHeld", ctx, 1.0))
                pct = sum(s.percentage_cy if "CY" in ctx_period else (s.percentage_py or 0)
                          for s in shareholders)
                self.facts.append(_pure_fact("in-ca:PercentageOfSharesHeld", ctx, pct))

            # Change percentage (duration)
            ctx = f"Directors_D_CY_3631_{category}"
            self.facts.append(_pure_fact("in-ca:PercentageOfChangeInSharesHeldDuringYear", ctx, 0))

    def _generate_tab_share_capital_facts(self):
        """Generate Tab_*_198 share capital table facts."""
        c = self.company
        total_shares_cy = sum(s.shares_held_cy or 0 for s in c.shareholders)
        total_shares_py = sum(s.shares_held_py or 0 for s in c.shareholders)
        face_value = 10
        sc_cy = total_shares_cy * face_value
        sc_py = total_shares_py * face_value
        increase_cy = sc_cy - sc_py
        shares_increase_cy = total_shares_cy - total_shares_py

        from .textblock_generator import create_text_block_fact

        for period, sc, shares in [("CY", sc_cy, total_shares_cy), ("PY", sc_py, total_shares_py)]:
            t_d = f"Tab_D_{period}_198_1"
            t_i = f"Tab_I_{period}_198_1"

            # Instant - main values
            self.facts.append(_monetary_fact("in-gaap:ShareCapital", t_i, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesOutstanding", t_i, shares))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesIssued", t_i, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesIssued", t_i, shares))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribedAndFullyPaid", t_i, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribedAndFullyPaid", t_i, shares))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesAuthorised", t_i, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesAuthorised", t_i, shares))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribed", t_i, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribed", t_i, shares))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesSubscribedButNotFullyPaid", t_i, 0))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesSubscribedButNotFullyPaid", t_i, 0))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesCalled", t_i, sc))
            self.facts.append(_monetary_fact("in-gaap:ValueOfSharesPaidUp", t_i, sc))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesPaidUp", t_i, shares))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesProposedToBeIssued", t_i, 0))
            self.facts.append(_monetary_fact("in-gaap:SharePremiumForSharesToBeAllotted", t_i, 0))
            self.facts.append(_monetary_fact("in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundPrincipal", t_i, 0))
            self.facts.append(_monetary_fact("in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundInterestAccrued", t_i, 0))
            self.facts.append(_monetary_fact("in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundAndInterestAccruedThereon", t_i, 0))

            # Instant - shares held by holding/subsidiary companies
            for elem in [
                "in-gaap:SharesInCompanyHeldByHoldingCompany",
                "in-gaap:SharesInCompanyHeldByUltimateHoldingCompany",
                "in-gaap:SharesInCompanyHeldBySubsidiariesOfItsHoldingCompany",
                "in-gaap:SharesInCompanyHeldBySubsidiariesOfItsUltimateHoldingCompany",
                "in-gaap:SharesInCompanyHeldByAssociatesOfItsHoldingCompany",
                "in-gaap:SharesInCompanyHeldByAssociatesOfItsUltimateHoldingCompany",
                "in-gaap:SharesInCompanyHeldByHoldingCompanyOrUltimateHoldingCompanyOrByItsSubsidiariesOrAssociates",
                "in-gaap:SharesReservedForIssueUnderOptionsAndContractsOrCommitmentsForSaleOfSharesOrDisinvestment",
            ]:
                self.facts.append(_shares_fact(elem, t_i, 0))

            # Duration - per share values
            self.facts.append(_per_share_fact("in-gaap:NominalValueOfPerEquityShare", t_d, face_value))
            self.facts.append(_per_share_fact("in-gaap:ParValuePerShare", t_d, face_value))
            self.facts.append(_per_share_fact("in-gaap:AmountPerShareCalledInCaseSharesNotFullyCalled", t_d, 0))
            self.facts.append(_text_fact("in-gaap:TypeOfShare", t_d, "Equity"))

            # Duration - aggregate amounts
            inc = increase_cy if period == "CY" else 0
            sh_inc = shares_increase_cy if period == "CY" else 0
            self.facts.append(_monetary_fact("in-gaap:AggregateAmountOfIncreaseInShareCapitalDuringPeriod", t_d, inc))
            self.facts.append(_shares_fact("in-gaap:AggregateNumberOfSharesIssuedDuringPeriod", t_d, sh_inc))
            self.facts.append(_monetary_fact("in-gaap:IncreaseDecreaseInShareCapital", t_d, inc))
            self.facts.append(_shares_fact("in-gaap:IncreaseDecreaseInNumberOfSharesOutstanding", t_d, sh_inc))

            # Duration - zero-value monetary items
            for elem in [
                "in-gaap:AmountOfBonusIssueDuringPeriod",
                "in-gaap:AmountOfEmployeeStockOptionPlanIssuedDuringPeriod",
                "in-gaap:AmountOfIssueAllottedForContractsWithoutPaymentReceivedInCashDuringPeriod",
                "in-gaap:AmountOfIssueUnderSchemeOfAmalgamationDuringPeriod",
                "in-gaap:AmountOfOtherIssueArisingOutOfConversionOfSecuritiesDuringPeriod",
                "in-gaap:AmountOfOtherIssuesDuringPeriod",
                "in-gaap:AmountOfOtherPreferentialAllotmentIssueDuringPeriod",
                "in-gaap:AmountOfOtherPrivatePlacementIssueDuringPeriod",
                "in-gaap:AmountOfPreferentialAllotmentIssueArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
                "in-gaap:AmountOfPrivatePlacementIssueArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
                "in-gaap:AmountOfPublicIssueDuringPeriod",
                "in-gaap:AmountOfRightsIssueDuringPeriod",
                "in-gaap:DecreaseInAmountOfSharesBoughtBack",
                "in-gaap:DecreaseInShareCapitalDuringPeriod",
                "in-gaap:OtherDecreaseInAmountOfShares",
            ]:
                self.facts.append(_monetary_fact(elem, t_d, 0))

            # Duration - zero-value share items
            for elem in [
                "in-ca:NumberOfSharesBoughtBack",
                "in-ca:NumberOfSharesIssuedAsBonusShares",
                "in-ca:NumberOfSharesIssuedInPublicOffering",
                "in-ca:NumberOfSharesIssuedUnderEmployeeStockOptionPlan",
                "in-ca:NumberOfSharesIssuedUnderSchemeOfAmalgamation",
                "in-ca:NumberOfSharesIssuedAsOtherPreferentialAllotment",
                "in-ca:NumberOfSharesAllottedForContractsWithoutPaymentReceivedInCash",
                "in-ca:NumberOfOtherIssuesOfShares",
                "in-ca:NumberOfOtherIssueOfSharesArisingOutOfConversionOfSecurities",
                "in-ca:OtherDecreaseInNumberOfShares",
                "in-ca:NumberOfSharesIssuedInOtherPrivatePlacement",
                "in-ca:NumberOfSharesIssuedInPrivatePlacementArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
                "in-ca:NumberOfSharesIssuedAsPreferentialAllotmentArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
                "in-ca:NumberOfSharesIssuedAsRights",
                "in-gaap:AggregateNumberOfFullyPaidUpSharesIssuedByWayOfBonusSharesDuringLastFiveYears",
                "in-gaap:AggregateNumberOfFullyPaidUpSharesIssuedPursuantToContractsWithoutPaymentBeingReceivedInCashDuringLastFiveYears",
                "in-gaap:AggregateNumberOfSharesBoughtBackDuringLastFiveYears",
                "in-gaap:DecreaseInNumberOfSharesDuringPeriod",
            ]:
                self.facts.append(_shares_fact(elem, t_d, 0))

            # Duration - text items
            self.facts.append(_text_fact("in-gaap:TermsAndConditionsOfSharesPendingAllotment", t_d, ""))
            self.facts.append(create_text_block_fact("in-gaap:TermsOfSecuritiesConvertibleIntoEquityPreferenceSharesIssuedAlongWithEarliestDateOfConversionInDescendingOrderStartingFromFarthestSuchDateTextBlock", t_d, "NA"))

        # PPY
        t_i_ppy = "Tab_I_PPY_198_1"
        self.facts.append(_monetary_fact("in-gaap:ShareCapital", t_i_ppy, sc_py))
        self.facts.append(_shares_fact("in-gaap:NumberOfSharesOutstanding", t_i_ppy, total_shares_py))

    def _generate_tab_shareholder_facts(self):
        """Generate Tab_*_309 shareholder details."""
        for i, sh in enumerate(self.company.shareholders, 1):
            for period, shares, pct in [("CY", sh.shares_held_cy, sh.percentage_cy),
                                         ("PY", sh.shares_held_py or 0, sh.percentage_py or 0)]:
                d_ctx = f"Tab_D_{period}_309_{i}"
                i_ctx = f"Tab_I_{period}_309_{i}"
                # Duration context - text facts
                self.facts.append(_text_fact("in-gaap:NameOfShareholder", d_ctx, sh.name))
                self.facts.append(_text_fact("in-ca:CountryOfIncorporationOrResidenceOfShareholder", d_ctx, "INDIA"))
                self.facts.append(_text_fact("in-gaap:TypeOfShare", d_ctx, "EQUITY"))
                self.facts.append(_text_fact("in-ca:PANOfShareholder", d_ctx, ""))
                # Instant context - numeric facts
                pct_val = pct / 100 if pct > 1 else pct
                self.facts.append(_pure_fact("in-gaap:PercentageOfShareholdingInCompany", i_ctx, pct_val))
                self.facts.append(_shares_fact("in-gaap:NumberOfSharesHeldInCompany", i_ctx, shares))

    def _generate_tab_reserves_facts(self):
        """Generate Tab_*_338 reserves movement."""
        ctx_d_cy = "Tab_D_CY_338_1"
        ctx_d_py = "Tab_D_PY_338_1"
        ctx_i_cy = "Tab_I_CY_338_1"
        ctx_i_py = "Tab_I_PY_338_1"
        ctx_i_ppy = "Tab_I_PPY_338_1"

        # Instant facts
        self.facts.append(_monetary_fact("in-gaap:Reserves", ctx_i_cy, 0))
        self.facts.append(_monetary_fact("in-gaap:Reserves", ctx_i_py, 0))
        self.facts.append(_monetary_fact("in-gaap:Reserves", ctx_i_ppy, 0))

        # Duration facts for CY and PY
        for ctx_d in [ctx_d_cy, ctx_d_py]:
            self.facts.append(_monetary_fact("in-gaap:ChangesInReserves", ctx_d, 0))
            self.facts.append(_monetary_fact("in-gaap:AdditionsToReserves", ctx_d, 0))
            self.facts.append(_monetary_fact("in-gaap:OtherAdditionsToReserves", ctx_d, 0))
            self.facts.append(_monetary_fact("in-gaap:ProfitLossForPeriod", ctx_d, 0))

    def _generate_tab_borrowing_facts(self):
        """Generate Tab_*_406 borrowing table and Borrowing_ dimensional contexts."""
        # Tab borrowing totals
        ctx_cy_1 = "Tab_I_CY_406_1"  # Long-term
        ctx_py_1 = "Tab_I_PY_406_1"
        ctx_cy_2 = "Tab_I_CY_406_2"  # Short-term
        ctx_py_2 = "Tab_I_PY_406_2"

        # Placeholder values (would need BS data)
        self.facts.append(_monetary_fact("in-gaap:Borrowings", ctx_cy_1, 0))
        self.facts.append(_monetary_fact("in-gaap:Borrowings", ctx_py_1, 0))
        self.facts.append(_monetary_fact("in-gaap:Borrowings", ctx_cy_2, 0))
        self.facts.append(_monetary_fact("in-gaap:Borrowings", ctx_py_2, 0))

    def _generate_borrowing_dimensional(self):
        """Generate Borrowing_ dimensional contexts for long/short term breakdowns."""
        for period in ["CY", "PY"]:
            # Long-term unsecured from related parties
            ctx_lt = f"Borrowing_I_{period}_406_LongTermMember_UnsecuredBorrowingsMember_LoansAndAdvancesFromRelatedPartiesMember"
            self.facts.append(_monetary_fact("in-gaap:Borrowings", ctx_lt, 0))

            # Short-term secured loans repayable on demand
            ctx_st = f"Borrowing_I_{period}_406_ShortTermMember_SecuredBorrowingsMember_LoansRepayableOnDemandMember"
            self.facts.append(_monetary_fact("in-gaap:Borrowings", ctx_st, 0))

    def _generate_tab_provisions_facts(self):
        """Generate Tab_*_550 provisions breakdown."""
        for period in ["CY", "PY"]:
            ctx = f"Tab_I_{period}_550_1"
            self.facts.append(_monetary_fact("in-gaap:Provisions", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionsForEmployeeBenefits", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionForCorporateTax", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionForOtherTax", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionGratuity", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionLeaveEncashment", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionPension", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionEmployeeInsuranceScheme", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:ProvisionOtherEmployeeRelatedLiabilities", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:CSRExpenditureProvision", ctx, 0))

    def _generate_tab_loans_facts(self):
        """Generate Tab_*_667 loans & advances breakdown."""
        for period in ["CY", "PY"]:
            ctx = f"Tab_I_{period}_667_2"
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvances", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesGross", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:AllowanceForBadAndDoubtfulLoansAndAdvances", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByOtherOfficers", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByDirectors", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByDirectorsOtherOfficersOrOthers", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByFirmsInWhichAnyDirectorIsPartner", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByPrivateCompaniesInWhichAnyDirectorIsMember", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByPrivateCompaniesInWhichAnyDirectorIsDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByFirmsOrCompaniesInWhichAnyDirectorIsPartnerOrDirector", ctx, 0))

    def _generate_tab_receivables_facts(self):
        """Generate Tab_*_794 trade receivables breakdown."""
        for period in ["CY", "PY"]:
            ctx = f"Tab_I_{period}_794_1"
            self.facts.append(_monetary_fact("in-gaap:TradeReceivables", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:TradeReceivablesGross", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:AllowanceForBadAndDoubtfulDebts", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:TradeReceivablesDueByDirectors", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:TradeReceivablesDueByDirectorsOtherOfficersOrOthers", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:TradeReceivablesDueByOtherOfficers", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:TradeReceivablesDueByFirmsInWhichAnyDirectorIsPartner", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:TradeReceivablesDueByFirmsOrCompaniesInWhichAnyDirectorIsPartnerOrDirector", ctx, 0))

    def _generate_tab_shareholding_totals(self):
        """Generate Tab_*_3631 promoter shareholding totals."""
        shareholders = self.company.shareholders
        if not shareholders:
            return

        total_cy = sum(s.shares_held_cy or 0 for s in shareholders)
        total_py = sum(s.shares_held_py or 0 for s in shareholders)

        ctx_d = "Tab_D_CY_3631_1"
        ctx_i_cy = "Tab_I_CY_3631_1"
        ctx_i_py = "Tab_I_PY_3631_1"

        self.facts.append(_shares_fact("in-ca:NumberOfSharesHeld", ctx_i_cy, total_cy))
        self.facts.append(_shares_fact("in-ca:NumberOfPhysicalSharesHeld", ctx_i_cy, total_cy))
        self.facts.append(_shares_fact("in-ca:NumberOfDematSharesHeld", ctx_i_cy, 0))
        self.facts.append(_pure_fact("in-ca:PercentageOfTotalSharesHeld", ctx_i_cy, 1.0))

        self.facts.append(_shares_fact("in-ca:NumberOfSharesHeld", ctx_i_py, total_py))
        self.facts.append(_shares_fact("in-ca:NumberOfPhysicalSharesHeld", ctx_i_py, total_py))
        self.facts.append(_shares_fact("in-ca:NumberOfDematSharesHeld", ctx_i_py, 0))
        self.facts.append(_pure_fact("in-ca:PercentageOfTotalSharesHeld", ctx_i_py, 1.0))

        self.facts.append(_pure_fact("in-ca:PercentageOfChangeInSharesHeldDuringYear", ctx_d, 0))

    def _generate_investment_classification(self):
        """Generate ClassificationOfNoncurrentInvestmentsDomain facts."""
        from .textblock_generator import create_text_block_fact

        for period in ["CY", "PY"]:
            ctx_i = f"ClassificationOfNoncurrentInvestmentsDomain_I_{period}_478_1_1"
            ctx_d = f"ClassificationOfNoncurrentInvestmentsDomain_D_{period}_478_1_1"

            self.facts.append(_monetary_fact("in-gaap:NoncurrentInvestments", ctx_i, 0))
            self.facts.append(_monetary_fact("in-gaap:DetailsOfShareOfEachPartnerInCapitalOfPartnershipFirm", ctx_i, 0))
            self.facts.append(_monetary_fact("in-gaap:AggregateAmountOfQuotedNoncurrentInvestments", ctx_i, 0))
            self.facts.append(_monetary_fact("in-gaap:AggregateAmountOfUnquotedNoncurrentInvestments", ctx_i, 0))
            self.facts.append(_monetary_fact("in-gaap:AggregateProvisionForDiminutionInValueOfNoncurrentInvestments", ctx_i, 0))
            self.facts.append(_monetary_fact("in-gaap:MarketValueOfQuotedNoncurrentInvestments", ctx_i, 0))
            self.facts.append(_text_fact("in-gaap:NatureOfNoncurrentInvestments", ctx_i, "NA"))

            self.facts.append(_text_fact("in-gaap:NatureOfNoncurrentInvestments", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:TypeOfNoncurrentInvestments", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:ClassOfNoncurrentInvestments", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:NameOfBodyCorporateInWhomInvestmentHasBeenMade", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:NameOfPartnershipFirmWhereNoncurrentInvestmentIsMade", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:NamesOfAllPartnersInPartnershipFirm", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:DetailsOfWhetherSuchBodyCorporateIsSubsidiaryAssociateJointVentureOrControlledSpecialPurposeEntity", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:DetailsOfNoncurrentInvestmentsMadeInBodyCorporateWhichArePartlyPaid", ctx_d, "NA"))
            self.facts.append(_text_fact("in-gaap:DetailsOfShareOfEachPartnerInProfitsOfPartnershipFirm", ctx_d, "NA"))
            self.facts.append(_shares_fact("in-gaap:NumberOfSharesOfNoncurrentInvestmentMadeInBodyCorporate", ctx_d, 0))
            self.facts.append(create_text_block_fact("in-gaap:DetailsOfNoncurrentInvestmentMadeInPartnershipFirmsExplanatoryTextBlock", ctx_d, "NA"))

    def _generate_subclassification_loans(self):
        """Generate Subclassification_Loans dimensional facts."""
        for period in ["CY", "PY"]:
            ctx = f"Subclassification_Loans_I_{period}_667_ShortTermMember_UnsecuredConsideredGoodMember_OtherLoansAndAdvancesMember"
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvances", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesGross", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:AllowanceForBadAndDoubtfulLoansAndAdvances", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByOtherOfficers", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByDirectors", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByDirectorsOtherOfficersOrOthers", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByFirmsInWhichAnyDirectorIsPartner", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByPrivateCompaniesInWhichAnyDirectorIsMember", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByPrivateCompaniesInWhichAnyDirectorIsDirector", ctx, 0))
            self.facts.append(_monetary_fact("in-gaap:LoansAndAdvancesDueByFirmsOrCompaniesInWhichAnyDirectorIsPartnerOrDirector", ctx, 0))

    def _generate_tab_inventory_facts(self):
        """Generate Tab_*_767 inventory valuation facts."""
        for period in ["CY", "PY"]:
            ctx_d = f"Tab_D_{period}_767_1"
            ctx_i = f"Tab_I_{period}_767_1"
            self.facts.append(_text_fact("in-gaap:ModeOfValuation", ctx_d, "FIFO"))
            self.facts.append(_monetary_fact("in-gaap:Inventories", ctx_i, 0))

    def _generate_tab_caro_facts(self):
        """Generate Tab_*_3018 CARO auditor report disclosures."""
        ctx = "Tab_D_CY_3018_4"

        caro_elements = [
            ("in-ca:DisclosureInAuditorsReportRelatingToFixedAssets", "The Company has maintained proper records."),
            ("in-ca:DisclosureInAuditorsReportRelatingToInventories", "The Company has maintained proper records."),
            ("in-ca:DisclosureInAuditorsReportRelatingToLoans", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToDepositsAccepted", "The Company has not accepted any deposits."),
            ("in-ca:DisclosureInAuditorsReportRelatingToMaintenanceOfCostRecords", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToManagerialRemuneration", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToNidhiCompany", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToTransactionsWithRelatedParties", "All transactions with related parties are at arm's length."),
            ("in-ca:DisclosureInAuditorsReportRelatingToPublicOfferAndTermLoansUsedForPurposeForWhichThoseWereRaised", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToFraudByTheCompanyOrOnTheCompanyByItsOfficersOrItsEmployeesReportedDuringPeriod", "No fraud reported."),
            ("in-ca:DisclosureInAuditorsReportRelatingToDefaultInRepaymentOfFinancialDues", "No defaults."),
            ("in-ca:DisclosureInAuditorsReportRelatingToNonCashTransactionsWithDirectorsOrPersonsConnectedWithHim", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToRegistrationUnderSection45IAOfReserveBankOfIndiaAct1934", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToPreferentialAllotmentOrPrivatePlacementOfSharesOrConvertibleDebentures", "Not Applicable"),
            ("in-ca:DisclosureInAuditorsReportRelatingToComplianceWithSection185And186OfCompaniesAct2013", "The Company has complied."),
            ("in-ca:DisclosureAboutLoansGrantedToPartiesCoveredUnderSection189OfCompaniesAct", "Not Applicable"),
            ("in-ca:DisclosureRelatingToPhysicalVerificationAndMaterialDiscrepanciesOfFixedAssets", "Physical verification conducted."),
            ("in-ca:DisclosureRelatingToQuantitativeDetailsOfFixedAssets", "Proper records maintained."),
            ("in-ca:DisclosureRelatingToTitleDeedsOfImmovableProperties", "Title deeds held in name of the company."),
            ("in-ca:DisclosureRelatingToTermsAndConditionsOfLoansGranted", "Not Applicable"),
            ("in-ca:DisclosureRegardingTermsOfRecoveryOfLoansGranted", "Not Applicable"),
            ("in-ca:DisclosureRegardingReceiptOfLoansGranted", "Not Applicable"),
        ]

        for elem, default_text in caro_elements:
            self.facts.append(_text_fact(elem, ctx, default_text))

        # Text block versions
        from .textblock_generator import create_text_block_fact
        self.facts.append(create_text_block_fact("in-ca:DisclosureInAuditorsReportRelatingToStatutoryDuesTextBlock", ctx, "The Company is regular in depositing statutory dues."))
        self.facts.append(create_text_block_fact("in-ca:DisclosureRelatingToRegularityInPaymentOfUndisputedStatutoryDuesTextBlock", ctx, "The Company is regular in depositing statutory dues."))
        self.facts.append(create_text_block_fact("in-ca:DisclosureRelatingToDisputedStatutoryDuesTextBlock", ctx, "Not Applicable"))

    def _generate_related_party_facts(self):
        """Generate RelatedPartiesDomain facts with default values."""
        c = self.company
        # Use related_parties if available, otherwise use directors as related parties
        related_parties = []
        if hasattr(c, 'related_parties') and c.related_parties:
            for rp in c.related_parties:
                related_parties.append({
                    'name': rp.name,
                    'relationship': rp.relationship,
                })
        else:
            # Generate from directors + shareholders as related parties
            seen = set()
            for d in (c.directors or []):
                if d.name not in seen:
                    related_parties.append({
                        'name': d.name,
                        'relationship': 'Key Management Personnel',
                    })
                    seen.add(d.name)
            for sh in (c.shareholders or []):
                if sh.name not in seen:
                    related_parties.append({
                        'name': sh.name,
                        'relationship': 'Promoter',
                    })
                    seen.add(sh.name)

        if not related_parties:
            related_parties = [{'name': 'NA', 'relationship': 'NA'}]

        # Ensure at least 5 entries (MCA V3 tool expects minimum entries)
        while len(related_parties) < 5:
            related_parties.append({'name': 'NA', 'relationship': 'NA'})

        for period in ["CY", "PY"]:
            for i, rp in enumerate(related_parties, 1):
                ctx = f"RelatedPartiesDomain_D_{period}_1375_{i}_{i}"
                self.facts.append(_text_fact("in-gaap:NameOfRelatedParty", ctx, rp['name']))
                self.facts.append(_text_fact("in-gaap:DescriptionOfNatureOfRelatedPartyRelationship", ctx, rp['relationship']))
                self.facts.append(_text_fact("in-gaap:DescriptionOfNatureOfTransactionsWithRelatedParty", ctx, "NA"))
                self.facts.append(_text_fact("in-ca:CountryOfIncorporationOrResidenceOfRelatedParty", ctx, "INDIA"))
                self.facts.append(_text_fact("in-ca:PermanentAccountNumberOfRelatedParty", ctx, ""))
                self.facts.append(_monetary_fact("in-gaap:AmountWrittenOffDuringPeriodInRespectOfDebtsDueFromRelatedParties", ctx, 0))
                self.facts.append(_monetary_fact("in-gaap:AmountWrittenBackDuringPeriodInRespectOfDebtsDueToRelatedParties", ctx, 0))
                # Add transaction income/expense based on position
                if i == 1:
                    self.facts.append(_monetary_fact("in-gaap:OtherRelatedPartyTransactionsIncome", ctx, 0))
                else:
                    self.facts.append(_monetary_fact("in-gaap:OtherRelatedPartyTransactionsExpense", ctx, 0))

    def _generate_material_contracts_facts(self):
        """Generate MaterialContractsArrangementsTransactionsAtArmsLengthBasisDomain facts."""
        c = self.company
        # Generate from directors + shareholders
        parties = []
        seen = set()
        for d in (c.directors or []):
            if d.name not in seen:
                parties.append({
                    'name': d.name,
                    'relationship': 'Key Management Personnel',
                })
                seen.add(d.name)
        for sh in (c.shareholders or []):
            if sh.name not in seen:
                parties.append({
                    'name': sh.name,
                    'relationship': 'Promoter',
                })
                seen.add(sh.name)

        if not parties:
            parties = [{'name': 'NA', 'relationship': 'NA'}]

        # Ensure at least 5 entries
        while len(parties) < 5:
            parties.append({'name': 'NA', 'relationship': 'NA'})

        for i, party in enumerate(parties, 1):
            ctx = f"MaterialContractsArrangementsTransactionsAtArmsLengthBasisDomain_D_CY_3763_{i}_{i}"
            self.facts.append(_text_fact("in-gaap:NameOfRelatedParty", ctx, party['name']))
            self.facts.append(_text_fact("in-ca:NatureOfRelatedPartyRelationship", ctx, party['relationship']))
            self.facts.append(_text_fact("in-ca:DescriptionOfNatureOfMaterialContractsArrangementsTransactionsWithRelatedParty", ctx, "NA"))
            self.facts.append(_text_fact("in-ca:DurationOfMaterialContractsArrangementsTransactionsWithRelatedParty", ctx, "NA"))
            self.facts.append(_bool_fact("in-ca:WhetherApprovalTakenFromBoardForMaterialContractsorArrangementsorTransactionsWithRelatedParty", ctx, False))

    def get_contexts_needed(self) -> List[str]:
        """Return list of dimensional context IDs generated."""
        return list(set(f.context_ref for f in self.facts))

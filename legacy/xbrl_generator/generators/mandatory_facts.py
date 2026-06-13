"""
Mandatory Zero-Value Facts Generator

Generates all mandatory ICAI C&I taxonomy elements that must be present
in MCA XBRL filings, even with zero values.
"""

from typing import List
from ..models.fact import XBRLFact, create_monetary_fact, create_shares_fact, create_pure_fact, create_text_fact


# Duration elements (D_CY + D_PY) - Monetary
MONETARY_DURATION_ELEMENTS = [
    "in-ca:DomesticSaleTradedGoods",
    "in-ca:DomesticTurnoverGoodsGross",
    "in-gaap:AcquisitionsThroughBusinessCombinationsTangibleAssets",
    "in-gaap:AdditionsOtherThanThroughBusinessCombinationsTangibleAssets",
    "in-gaap:AdditionsToReserves",
    "in-gaap:AdjustmentsForDecreaseIncreaseInInventories",
    "in-gaap:AdjustmentsForDecreaseIncreaseInOtherCurrentAssets",
    "in-gaap:AdjustmentsForDecreaseIncreaseInTradeReceivables",
    "in-gaap:AdjustmentsForDepreciationAndAmortisationExpense",
    "in-gaap:AdjustmentsForDividendIncome",
    "in-gaap:AdjustmentsForFinanceCosts",
    "in-gaap:AdjustmentsForIncreaseDecreaseInOtherCurrentLiabilities",
    "in-gaap:AdjustmentsForIncreaseDecreaseInTradePayables",
    "in-gaap:AdjustmentsForReconcileProfitLoss",
    "in-gaap:AdjustmentsForWorkingCapital",
    "in-gaap:AdjustmentsToProfitLoss",
    "in-gaap:AggregateAmountOfIncreaseInShareCapitalDuringPeriod",
    "in-gaap:AmountOfBonusIssueDuringPeriod",
    "in-gaap:AmountOfDividendRemittedInForeignCurrency",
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
    "in-gaap:BadDebtsAdvancesWrittenOff",
    "in-gaap:BadDebtsWrittenOff",
    "in-gaap:BrokerageDiscountsRebatesOnRevenueFromSaleOfServices",
    "in-gaap:CSRExpenditure",
    "in-gaap:CapitalSubsidiesOrGrantsReceivedFromGovernmentAuthorities",
    "in-gaap:CashFlowsFromUsedInFinancingActivitiesBeforeExtraordinaryItems",
    "in-gaap:CashFlowsFromUsedInInvestingActivitiesBeforeExtraordinaryItems",
    "in-gaap:CashFlowsFromUsedInOperatingActivitiesBeforeExtraordinaryItems",
    "in-gaap:CashFlowsFromUsedInOperations",
    "in-gaap:CentralExciseDuty",
    "in-gaap:ChangesInInventoriesOfFinishedGoods",
    "in-gaap:ChangesInReserves",
    "in-gaap:ChangesInTangibleAssets",
    "in-gaap:ConsumptionOfStoresAndSpareParts",
    "in-gaap:CostFreight",
    "in-gaap:CostTransportation",
    "in-gaap:CurrentTaxPertainingToCurrentYear",
    "in-gaap:DecreaseInAmountOfSharesBoughtBack",
    "in-gaap:DecreaseInShareCapitalDuringPeriod",
    "in-gaap:DepositsAcceptedOrRenewedDuringPeriod",
    "in-gaap:DepositsMaturedAndClaimedButNotPaidDuringPeriod",
    "in-gaap:DepreciationExpense",
    "in-gaap:DepreciationTangibleAssets",
    "in-gaap:DirectorsSittingFees",
    "in-gaap:DisposalsTangibleAssets",
    "in-gaap:DisposalsTangibleAssetsOthers",
    "in-gaap:DisposalsTangibleAssetsThroughDemergers",
    "in-gaap:DividendIncome",
    "in-gaap:DividendIncomeLongTermEquitySecurities",
    "in-gaap:DividendIncomeLongTermInvestments",
    "in-gaap:DividendsReceivedClassifiedAsInvestingActivities",
    "in-gaap:EarningsInForeignCurrency",
    "in-gaap:EarningsOnInterest",
    "in-gaap:EarningsOnInterestAndDividend",
    "in-gaap:ElectricityExpenses",
    "in-gaap:ExpenditureInForeignCurrency",
    "in-gaap:ExpenditureOnDividendPaid",
    "in-gaap:FinalDividendRemittedInForeignCurrency",
    "in-gaap:FinancingChargesWrittenOff",
    "in-gaap:ImpairmentLossRecognisedInProfitOrLossTangibleAssets",
    "in-gaap:IncomeTaxesPaidRefund",
    "in-gaap:IncreaseDecreaseInCashAndCashEquivalents",
    "in-gaap:IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges",
    "in-gaap:IncreaseDecreaseInShareCapital",
    "in-gaap:IncreaseDecreaseThroughNetExchangeDifferencesTangibleAssets",
    "in-gaap:Insurance",
    "in-gaap:InterestExpense",
    "in-gaap:InterestExpenseLongTermLoans",
    "in-gaap:InterestExpenseLongTermLoansBanks",
    "in-gaap:InterestIncome",
    "in-gaap:InterestIncomeOnCurrentInvestments",
    "in-gaap:InterestOnFixedDepositsCurrentInvestments",
    "in-gaap:InterestPaidClassifiedAsFinancingActivities",
    "in-gaap:InterestReceivedClassifiedAsInvestingActivities",
    "in-gaap:LossOnDisposalDiscardDemolishmentAndDestructionOfDepreciableTangibleAsset",
    "in-gaap:LossOnDisposalOfIntangibleAsset",
    "in-gaap:ManagerialRemuneration",
    "in-gaap:MiscellaneousExpenditureWrittenOff",
    "in-gaap:MiscellaneousExpenses",
    "in-gaap:MiscellaneousOtherNonoperatingIncome",
    "in-gaap:MiscellaneousOtherOperatingRevenues",
    "in-gaap:NetGainLossOnForeignCurrencyFluctuationsTreatedAsOtherOperatingRevenue",
    "in-gaap:OtherAdditionsToReserves",
    "in-gaap:OtherAdjustmentsForNoncashItems",
    "in-gaap:OtherAdjustmentsTangibleAssets",
    "in-gaap:OtherAdjustmentsTangibleAssetsOthers",
    "in-gaap:OtherAllowancesDeductionsOnRevenueFromSaleOfServices",
    "in-gaap:OtherDecreaseInAmountOfShares",
    "in-gaap:OtherInflowsOutflowsOfCashClassifiedAsInvestingActivities",
    "in-gaap:OtherNonoperatingIncome",
    "in-gaap:OtherOperatingRevenues",
    "in-gaap:PaymentForAuditServices",
    "in-gaap:PaymentsToAuditor",
    "in-gaap:PowerAndFuel",
    "in-gaap:ProceedsFromBorrowingsClassifiedAsFinancingActivities",
    "in-gaap:ProceedsFromIssuingOtherEquityInstruments",
    "in-gaap:ProceedsFromSalesOfTangibleAssetsClassifiedAsInvestingActivities",
    "in-gaap:ProfitBeforeExtraordinaryItemsAndTax",
    "in-gaap:ProfitBeforePriorPeriodItemsExceptionalItemsExtraordinaryItemsAndTax",
    "in-gaap:ProfitLossForPeriodBeforeMinorityInterest",
    "in-gaap:ProfitLossForPeriodFromContinuingOperations",
    "in-gaap:ProvisionBadDoubtfulDebtsCreated",
    "in-gaap:ProvisionBadDoubtfulLoansAdvancesCreated",
    "in-gaap:PurchaseOfTangibleAssetsClassifiedAsInvestingActivities",
    "in-gaap:RatesAndTaxesExcludingTaxesOnIncome",
    "in-gaap:RemunerationToDirectors",
    "in-gaap:Rent",
    "in-gaap:RepairsToBuilding",
    "in-gaap:RepairsToMachinery",
    "in-gaap:RepaymentsOfBorrowingsClassifiedAsFinancingActivities",
    "in-gaap:ReturnsOnRevenueFromSaleOfServices",
    "in-gaap:RevaluationIncreaseDecreaseTangibleAssets",
    "in-gaap:RevenueAdmissionFees",
    "in-gaap:RevenueAdvertisingPublicity",
    "in-gaap:RevenueAgencies",
    "in-gaap:RevenueAirwayOperations",
    "in-gaap:RevenueCommunicationServices",
    "in-gaap:RevenueCourierServices",
    "in-gaap:RevenueEducationalActivities",
    "in-gaap:RevenueEntertainment",
    "in-gaap:RevenueErectioningCommissioning",
    "in-gaap:RevenueFromOperationsOtherThanFinanceCompany",
    "in-gaap:RevenueFromSaleOfProducts",
    "in-gaap:RevenueFromSaleOfProductsGross",
    "in-gaap:RevenueFromSaleOfServices",
    "in-gaap:RevenueFromSaleOfServicesGross",
    "in-gaap:RevenueHardwareMaintenance",
    "in-gaap:RevenueHireCharges",
    "in-gaap:RevenueHospitalsHealthcareClinics",
    "in-gaap:RevenueHotels",
    "in-gaap:RevenueInformationTechnologyConsultancy",
    "in-gaap:RevenueInformationTechnologyServices",
    "in-gaap:RevenueInfrastructureServices",
    "in-gaap:RevenueJobWork",
    "in-gaap:RevenueLeaseRentals",
    "in-gaap:RevenueLogisticsTransportServices",
    "in-gaap:RevenueMembershipSubscriptionsFees",
    "in-gaap:RevenueOtherServices",
    "in-gaap:RevenueRealEstatePropertyDevelopment",
    "in-gaap:RevenueRepairsMaintenance",
    "in-gaap:RevenueRoadwayOperations",
    "in-gaap:RevenueSoftwareDevelopment",
    "in-gaap:RevenueSubsidiesOrGrantsReceivedFromGovernmentAuthorities",
    "in-gaap:RevenueValueAddedServices",
    "in-gaap:RevenueWaterwayOperations",
    "in-gaap:ReversalOfImpairmentLossRecognisedInProfitOrLossTangibleAssets",
    "in-gaap:SalariesAndWages",
    "in-gaap:SalaryToDirectors",
    "in-gaap:WriteOffAssets",
]

# Instant elements (I_CY + I_PY) - Monetary
MONETARY_INSTANT_ELEMENTS = [
    "in-gaap:AggregateAmountOfQuotedNoncurrentInvestments",
    "in-gaap:AggregateAmountOfTradeReceivablesOutstandingForPeriodExceedingSixMonths",
    "in-gaap:AggregateAmountOfUnquotedNoncurrentInvestments",
    "in-gaap:AggregateProvisionForDiminutionInValueOfNoncurrentInvestments",
    "in-gaap:AllowanceForBadAndDoubtfulDebts",
    "in-gaap:AmountOfDividendsProposedToBeDistributedToEquityShareholders",
    "in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundAndInterestAccruedThereon",
    "in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundInterestAccrued",
    "in-gaap:ApplicationMoneyReceivedForAllotmentOfSecuritiesAndDueForRefundPrincipal",
    "in-gaap:BalanceWithBanks",
    "in-gaap:BalancesHeldWithBanksToExtentHeldAsMarginMoney",
    "in-gaap:BalancesHeldWithBanksToExtentHeldAsMarginMoneyOrSecurityAgainstBorrowingsGuaranteesOrOtherCommitments",
    "in-gaap:BankDepositsWithMoreThanTwelveMonthsMaturity",
    "in-gaap:CashAndCashEquivalents",
    "in-gaap:CashOnHand",
    "in-gaap:Commitments",
    "in-gaap:ContingentLiabilitiesAndCommitments",
    "in-gaap:CurrentInvestments",
    "in-gaap:CurrentLiabilitiesPortionOfShareApplicationMoneyPendingAllotment",
    "in-gaap:DebenturesClaimedButNotPaid",
    "in-gaap:DepositsMaturedAndClaimedButNotPaid",
    "in-gaap:DepositsMaturedButNotClaimed",
    "in-gaap:FixedAssets",
    "in-gaap:FixedDepositsWithBanks",
    "in-gaap:GrossAmountDueToCustomersForContractWorkNoncurrent",
    "in-gaap:InterestAccruedAndDueOnBorrowings",
    "in-gaap:InterestAccruedAndDueOnPublicDeposits",
    "in-gaap:InterestAccruedButNotDueOnBorrowings",
    "in-gaap:InterestAccruedButNotDueOnPublicDeposits",
    "in-gaap:InterestOnDepositsAccruedAndDueButNotPaid",
    "in-gaap:InterestUnclaimedAmount",
    "in-gaap:LongTermLoansAndAdvances",
    "in-gaap:LongTermProvisions",
    "in-gaap:MarketValueOfQuotedNoncurrentInvestments",
    "in-gaap:NoncurrentInvestments",
    "in-gaap:OtherBalancesWithBanks",
    "in-gaap:OtherCommitments",
    "in-gaap:OtherCurrentAssetsOthers",
    "in-gaap:OtherCurrentLiabilitiesOthers",
    "in-gaap:OtherLongTermLiabilities",
    "in-gaap:OtherNoncurrentAssetsOthers",
    "in-gaap:OtherPayablesCurrent",
    "in-gaap:OthersLongTerm",
    "in-gaap:OthersLongTermOthers",
    "in-gaap:PublicDepositPayableCurrent",
    "in-gaap:ShareApplicationMoneyPendingAllotment",
    "in-gaap:ShareNoncurrentInvestmentsJointVentures",
    "in-gaap:SharePremiumForSharesToBeAllotted",
    "in-gaap:ShortTermBorrowings",
    "in-gaap:ShortTermProvisions",
    "in-gaap:TradePayables",
    "in-gaap:TradePayablesLongTerm",
    "in-gaap:TradeReceivablesGross",
    "in-gaap:UnclaimedMaturedDebentures",
    "in-gaap:UnclaimedMaturedDeposits",
    "in-gaap:UnclaimedShareApplicationRefundMoney",
    "in-gaap:UnpaidDividends",
    "in-gaap:UnpaidMaturedDebenturesAndInterestAccruedThereon",
    "in-gaap:UnpaidMaturedDepositsAndInterestAccruedThereon",
    "in-gaap:ValueOfSharesAuthorised",
    "in-gaap:ValueOfSharesCalled",
    "in-gaap:ValueOfSharesIssued",
    "in-gaap:ValueOfSharesPaidUp",
    "in-gaap:ValueOfSharesSubscribed",
    "in-gaap:ValueOfSharesSubscribedAndFullyPaid",
    "in-gaap:ValueOfSharesSubscribedButNotFullyPaid",
]

# Instant elements needing PPY too
MONETARY_INSTANT_PPY_ELEMENTS = [
    "in-gaap:CashAndCashEquivalentsCashFlowStatement",
    "in-gaap:Reserves",
]

# Duration elements - Shares unit
SHARES_DURATION_ELEMENTS = [
    "in-ca:NumberOfOtherIssueOfSharesArisingOutOfConversionOfSecurities",
    "in-ca:NumberOfOtherIssuesOfShares",
    "in-ca:NumberOfSharesAllottedForContractsWithoutPaymentReceivedInCash",
    "in-ca:NumberOfSharesBoughtBack",
    "in-ca:NumberOfSharesIssuedAsBonusShares",
    "in-ca:NumberOfSharesIssuedAsOtherPreferentialAllotment",
    "in-ca:NumberOfSharesIssuedAsPreferentialAllotmentArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
    "in-ca:NumberOfSharesIssuedAsRights",
    "in-ca:NumberOfSharesIssuedInOtherPrivatePlacement",
    "in-ca:NumberOfSharesIssuedInPrivatePlacementArisingOutOfConversionOfDebenturesPreferenceSharesDuringPeriod",
    "in-ca:NumberOfSharesIssuedInPublicOffering",
    "in-ca:NumberOfSharesIssuedUnderEmployeeStockOptionPlan",
    "in-ca:NumberOfSharesIssuedUnderSchemeOfAmalgamation",
    "in-ca:OtherDecreaseInNumberOfShares",
    "in-gaap:AggregateNumberOfFullyPaidUpSharesIssuedByWayOfBonusSharesDuringLastFiveYears",
    "in-gaap:AggregateNumberOfFullyPaidUpSharesIssuedPursuantToContractsWithoutPaymentBeingReceivedInCashDuringLastFiveYears",
    "in-gaap:AggregateNumberOfSharesBoughtBackDuringLastFiveYears",
    "in-gaap:AggregateNumberOfSharesIssuedDuringPeriod",
    "in-gaap:DecreaseInNumberOfSharesDuringPeriod",
    "in-gaap:IncreaseDecreaseInNumberOfSharesOutstanding",
]

# Instant elements - Shares unit
SHARES_INSTANT_ELEMENTS = [
    "in-ca:NumberOfDematSharesHeld",
    "in-ca:NumberOfPhysicalSharesHeld",
    "in-ca:NumberOfSharesHeld",
    "in-gaap:NumberOfSharesAuthorised",
    "in-gaap:NumberOfSharesIssued",
    "in-gaap:NumberOfSharesOutstanding",
    "in-gaap:NumberOfSharesPaidUp",
    "in-gaap:NumberOfSharesProposedToBeIssued",
    "in-gaap:NumberOfSharesSubscribed",
    "in-gaap:NumberOfSharesSubscribedAndFullyPaid",
    "in-gaap:NumberOfSharesSubscribedButNotFullyPaid",
    "in-gaap:SharesInCompanyHeldByAssociatesOfItsHoldingCompany",
    "in-gaap:SharesInCompanyHeldByAssociatesOfItsUltimateHoldingCompany",
    "in-gaap:SharesInCompanyHeldByHoldingCompany",
    "in-gaap:SharesInCompanyHeldByHoldingCompanyOrUltimateHoldingCompanyOrByItsSubsidiariesOrAssociates",
    "in-gaap:SharesInCompanyHeldBySubsidiariesOfItsHoldingCompany",
    "in-gaap:SharesInCompanyHeldBySubsidiariesOfItsUltimateHoldingCompany",
    "in-gaap:SharesInCompanyHeldByUltimateHoldingCompany",
    "in-gaap:SharesReservedForIssueUnderOptionsAndContractsOrCommitmentsForSaleOfSharesOrDisinvestment",
]

# Duration elements - Pure (ratios/percentages)
PURE_DURATION_ELEMENTS = [
    "in-ca:NumberOfEmployeesInTheCompanyAtTheEndOfTheFinancialYear",
    "in-ca:NumberOfMeetingsOfBoard",
    "in-ca:NumberOfPersonShareApplicationMoneyPaidDuringYear",
    "in-ca:NumberOfPersonShareApplicationMoneyReceivedDuringYear",
    "in-ca:NumberOfWarrantsConvertedIntoDebenturesDuringPeriod",
    "in-ca:NumberOfWarrantsConvertedIntoEquitySharesDuringPeriod",
    "in-ca:NumberOfWarrantsConvertedIntoPreferenceSharesDuringPeriod",
    "in-ca:NumberOfWarrantsIssuedDuringPeriodINR",
    "in-ca:NumberOfWarrantsIssuedDuringPeriodInForeignCurrency",
    "in-ca:PercentageOfChangeInSharesHeldDuringYear",
    "in-gaap:AdditionsToEquityShareWarrantsDuringPeriod",
    "in-gaap:ChangesInEquityShareWarrantsDuringPeriod",
    "in-gaap:DeductionsInEquityShareWarrantsDuringPeriod",
    "in-gaap:NumberOfInstrumentsOtherInstrumentsGranted",
    "in-gaap:PercentageOfProposedDividend",
]

# Instant elements - Pure
PURE_INSTANT_ELEMENTS = [
    "in-ca:EquityShareWarrantsForExistingMembers",
    "in-ca:EquityShareWarrantsForOthers",
    "in-ca:NumberOfPersonShareApplicationMoneyPaidAsAtEndOfYear",
    "in-ca:NumberOfPersonShareApplicationMoneyReceivedAsAtEndOfYear",
    "in-ca:PercentageOfTotalSharesHeld",
    "in-gaap:EquityShareWarrants",
]

# Duration text/other elements
TEXT_DURATION_ELEMENTS = [
    "in-ca:DateOfEndOfReportingPeriod",
    "in-ca:DateOfStartOfReportingPeriod",
    "in-ca:DescriptionOfStateOfCompaniesAffair",
    "in-ca:DetailsOfMaterialChangesAndCommitmentOccurredDuringPeriodAffectingFinancialPositionOfCompany",
    "in-ca:DetailsRegardingEnergyConservation",
    "in-ca:DetailsRegardingForeignExchangeEarningsAndOutgo",
    "in-ca:DetailsRegardingTechnologyAbsorption",
    "in-ca:DisclosureForCompaniesCoveredUnderSubSection1OfSection178OnDirectorsAppointmentAndRemunerationIncludingOtherMattersProvidedUnderSubSection3OfSection178TextBlock",
    "in-ca:DisclosureOfExtractOfAnnualReturnAsProvidedUnderSubSection3OfSection92TextBlock",
    "in-ca:DisclosureOfStatementOnDeclarationGivenByIndependentDirectorsUnderSubSection6OfSection149TextBlock",
    "in-ca:DisclosureRelatingToAmountsIfAnyWhichIsProposedToCarryToAnyReserves",
    "in-ca:DisclosuresInDirectorsResponsibilityStatement",
    "in-ca:DisclosuresRelatingToAmountRecommendedToBePaidAsDividend",
    "in-ca:ParticularsOfContractsArrangementsWithRelatedPartiesUnderSubSection1OfSection188TextBlock",
    "in-ca:ParticularsOfLoansGuaranteeInvestmentUnderSection186TextBlock",
    "in-ca:PermanentAccountNumberOfEntity",
    "in-ca:WhetherCompanyIsSubsidiaryCompany",
    "in-ca:WhetherMaintenanceOfCostRecordsByCompanyHasBeenMandatedUnderCompaniesCostRecordsAndAuditRules2014",
    "in-ca:WhetherMoneyRaisedFromPublicOfferingDuringYear",
    "in-gaap:AmountOfPerShareDividendProposedToBeDistributedToEquityShareholders",
    "in-gaap:AmountOfPerShareDividendProposedToBeDistributedToPreferenceShareholders",
    "in-gaap:BasicEarningPerEquityShare",
    "in-gaap:DepreciationMethodTangibleAssets",
    "in-gaap:DilutedEarningsPerEquityShare",
    "in-gaap:DisclosureOfNotesOnBorrowingsExplanatoryTextBlock",
    "in-gaap:ExplanationOfSignificantRestrictionsOnRightOfOwnershipRealizabilityOfInvestmentsOrRemittanceOfIncomeOrProceedsOfDisposal",
    "in-gaap:ModeOfValuation",
    "in-gaap:NatureOfOtherCommitments",
    "in-gaap:NominalValueOfPerEquityShare",
    "in-gaap:TermsAndConditionsOfSharesPendingAllotment",
    "in-gaap:TermsOfSecuritiesConvertibleIntoEquityPreferenceSharesIssuedAlongWithEarliestDateOfConversionInDescendingOrderStartingFromFarthestSuchDateTextBlock",
    "in-gaap:UsefulLivesOrDepreciationRatesTangibleAssets",
    "in-gaap:WhetherAnyOperatingLeaseHasBeenConvertedToFinancialLeaseOrViceVersa",
    "in-gaap:WhetherCashFlowStatementIsApplicableOnCompany",
    "in-gaap:WhetherCompanyHasInvestedInAssociates",
    "in-gaap:WhetherCompanyHasInvestedInJointVentures",
    "in-gaap:WhetherProvisionsOfCorporateSocialResponsibilityAreApplicableOnCompany",
    "in-gaap:WhetherThereAreAnyRelatedPartyTransactionsDuringYear",
    "in-gaap:WhetherThereAreAnyShareholdersHoldingMoreThanFivePerCentSharesInCompany",
]


def generate_mandatory_zero_facts(existing_facts: List[XBRLFact] = None) -> List[XBRLFact]:
    """Generate mandatory zero-value facts that are missing."""
    facts = []
    existing = set()
    if existing_facts:
        existing = {(f.element, f.context_ref) for f in existing_facts}

    def _add(element, context, fact):
        if (element, context) not in existing:
            facts.append(fact)

    # Monetary duration (D_CY + D_PY)
    for elem in MONETARY_DURATION_ELEMENTS:
        _add(elem, "D_CY", create_monetary_fact(elem, "D_CY", 0))
        _add(elem, "D_PY", create_monetary_fact(elem, "D_PY", 0))

    # Monetary instant (I_CY + I_PY)
    for elem in MONETARY_INSTANT_ELEMENTS:
        _add(elem, "I_CY", create_monetary_fact(elem, "I_CY", 0))
        _add(elem, "I_PY", create_monetary_fact(elem, "I_PY", 0))

    # Monetary instant with PPY
    for elem in MONETARY_INSTANT_PPY_ELEMENTS:
        _add(elem, "I_CY", create_monetary_fact(elem, "I_CY", 0))
        _add(elem, "I_PY", create_monetary_fact(elem, "I_PY", 0))
        _add(elem, "I_PPY", create_monetary_fact(elem, "I_PPY", 0))

    # Shares duration
    for elem in SHARES_DURATION_ELEMENTS:
        _add(elem, "D_CY", create_shares_fact(elem, "D_CY", 0))
        _add(elem, "D_PY", create_shares_fact(elem, "D_PY", 0))

    # Shares instant
    for elem in SHARES_INSTANT_ELEMENTS:
        _add(elem, "I_CY", create_shares_fact(elem, "I_CY", 0))
        _add(elem, "I_PY", create_shares_fact(elem, "I_PY", 0))

    # Pure duration
    for elem in PURE_DURATION_ELEMENTS:
        _add(elem, "D_CY", create_pure_fact(elem, "D_CY", 0))
        _add(elem, "D_PY", create_pure_fact(elem, "D_PY", 0))

    # Pure instant
    for elem in PURE_INSTANT_ELEMENTS:
        _add(elem, "I_CY", create_pure_fact(elem, "I_CY", 0))
        _add(elem, "I_PY", create_pure_fact(elem, "I_PY", 0))

    # Text duration (empty string)
    for elem in TEXT_DURATION_ELEMENTS:
        _add(elem, "D_CY", create_text_fact(elem, "D_CY", ""))
        _add(elem, "D_PY", create_text_fact(elem, "D_PY", ""))

    return facts

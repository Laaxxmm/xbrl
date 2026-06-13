"""
Element Mapper

Maps financial statement line item descriptions to XBRL element names.
Supports pattern matching and direct mappings.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union
from dataclasses import dataclass


@dataclass
class ElementMapping:
    """Represents a mapping from description to XBRL element."""
    element: str
    namespace: str = "in-gaap"
    period_type: str = "instant"
    unit: str = "INR"
    balance: str = ""  # credit or debit
    patterns: List[str] = None
    
    def get_full_element(self) -> str:
        """Get fully qualified element name with namespace prefix."""
        return f"{self.namespace}:{self.element}"


class ElementMapper:
    """
    Maps descriptions and element names to XBRL elements.
    
    Supports:
    - Direct element name mappings
    - Pattern-based description matching
    - Fuzzy matching for common variations
    """
    
    def __init__(self, mappings_file: Union[str, Path] = None):
        self.direct_mappings: Dict[str, ElementMapping] = {}
        self.pattern_mappings: List = []  # (regex, mapping, pattern_length)
        self._load_default_mappings()

        if mappings_file:
            self.load_mappings(mappings_file)

        # Sort by pattern length descending so longer/more specific patterns match first
        self.pattern_mappings.sort(key=lambda x: x[2], reverse=True)
    
    def _load_default_mappings(self):
        """Load default element mappings."""
        # Balance Sheet - Equity
        self._add_mapping("ShareCapital", "in-gaap", "instant", "INR", "credit",
                         ["share capital", "equity share capital", "paid up capital"])
        self._add_mapping("ReservesAndSurplus", "in-gaap", "instant", "INR", "credit",
                         ["reserves and surplus", "reserves & surplus", "retained earnings"])
        self._add_mapping("ShareholdersFunds", "in-gaap", "instant", "INR", "credit",
                         ["shareholders' funds", "shareholders funds", "total equity"])
        
        # Balance Sheet - Liabilities
        self._add_mapping("LongTermBorrowings", "in-gaap", "instant", "INR", "credit",
                         ["long-term borrowings", "long term borrowings", "term loans"])
        self._add_mapping("ShortTermBorrowings", "in-gaap", "instant", "INR", "credit",
                         ["short-term borrowings", "short term borrowings", "working capital loans"])
        self._add_mapping("DeferredTaxLiabilitiesNet", "in-gaap", "instant", "INR", "credit",
                         ["deferred tax liability", "deferred tax liabilities", "deferred tax laibilities"])
        self._add_mapping("TradePayables", "in-gaap", "instant", "INR", "credit",
                         ["trade payables", "sundry creditors", "accounts payable"])
        self._add_mapping("OtherCurrentLiabilities", "in-gaap", "instant", "INR", "credit",
                         ["other current liabilities"])
        self._add_mapping("LongTermProvisions", "in-gaap", "instant", "INR", "credit",
                         ["long-term provisions", "long term provisions"])
        self._add_mapping("OtherLongTermLiabilities", "in-gaap", "instant", "INR", "credit",
                         ["other long-term liabilities", "other long term liabilities"])
        self._add_mapping("ShortTermProvisions", "in-gaap", "instant", "INR", "credit",
                         ["short-term provisions", "short term provisions"])
        self._add_mapping("CurrentLiabilities", "in-gaap", "instant", "INR", "credit",
                         ["current liabilities", "total current liabilities", "total current liabilities"])
        self._add_mapping("NoncurrentLiabilities", "in-gaap", "instant", "INR", "credit",
                         ["non-current liabilities", "noncurrent liabilities"])
        self._add_mapping("EquityAndLiabilities", "in-gaap", "instant", "INR", "credit",
                         ["equity and liabilities", "total equity and liabilities"])
        
        # Balance Sheet - Assets
        self._add_mapping("TangibleAssets", "in-gaap", "instant", "INR", "debit",
                         ["tangible assets", "property plant and equipment", "fixed assets", "ppe"])
        self._add_mapping("IntangibleAssets", "in-gaap", "instant", "INR", "debit",
                         ["intangible assets"])
        self._add_mapping("CapitalWorkInProgress", "in-gaap", "instant", "INR", "debit",
                         ["capital work-in-progress", "capital work in progress", "cwip"])
        self._add_mapping("DeferredTaxAssetsNet", "in-gaap", "instant", "INR", "debit",
                         ["deferred tax assets", "deferred tax asset"])
        self._add_mapping("CurrentInvestments", "in-gaap", "instant", "INR", "debit",
                         ["current investments"])
        self._add_mapping("NoncurrentInvestments", "in-gaap", "instant", "INR", "debit",
                         ["non-current investments", "noncurrent investments", "long term investments"])
        self._add_mapping("LongTermLoansAndAdvances", "in-gaap", "instant", "INR", "debit",
                         ["long-term loans and advances", "long term loans"])
        self._add_mapping("OtherNoncurrentAssets", "in-gaap", "instant", "INR", "debit",
                         ["other non-current assets", "other non- current assets", "other noncurrent assets"])
        self._add_mapping("NoncurrentAssets", "in-gaap", "instant", "INR", "debit",
                         ["non-current assets", "noncurrent assets", "total non-current assets"])
        self._add_mapping("Inventories", "in-gaap", "instant", "INR", "debit",
                         ["inventories", "stock", "inventory"])
        self._add_mapping("TradeReceivables", "in-gaap", "instant", "INR", "debit",
                         ["trade receivables", "sundry debtors", "accounts receivable"])
        self._add_mapping("CashAndBankBalances", "in-gaap", "instant", "INR", "debit",
                         ["cash and bank balances", "cash and cash equivalents", "cash"])
        self._add_mapping("ShortTermLoansAndAdvances", "in-gaap", "instant", "INR", "debit",
                         ["short-term loans and advances", "short term loans", "short term loans and advances"])
        self._add_mapping("OtherCurrentAssets", "in-gaap", "instant", "INR", "debit",
                         ["other current assets"])
        self._add_mapping("CurrentAssets", "in-gaap", "instant", "INR", "debit",
                         ["current assets", "total current assets"])
        self._add_mapping("Assets", "in-gaap", "instant", "INR", "debit",
                         ["total assets", "assets"])
        
        # Profit & Loss - Revenue
        self._add_mapping("RevenueFromSaleOfProducts", "in-gaap", "duration", "INR", "credit",
                         ["revenue from sale of products", "sales", "turnover"])
        self._add_mapping("RevenueFromSaleOfServices", "in-gaap", "duration", "INR", "credit",
                         ["revenue from sale of services", "service revenue"])
        self._add_mapping("RevenueFromOperations", "in-gaap", "duration", "INR", "credit",
                         ["revenue from operations", "operating revenue"])
        self._add_mapping("OtherIncome", "in-gaap", "duration", "INR", "credit",
                         ["other income"])
        self._add_mapping("Revenue", "in-gaap", "duration", "INR", "credit",
                         ["total revenue", "revenue", "total income"])
        
        # Profit & Loss - Expenses
        self._add_mapping("CostOfMaterialsConsumed", "in-gaap", "duration", "INR", "debit",
                         ["cost of materials consumed", "material consumption", "raw material consumed"])
        self._add_mapping("PurchasesOfStockInTrade", "in-gaap", "duration", "INR", "debit",
                         ["purchases of stock-in-trade", "purchases"])
        self._add_mapping("ChangesInInventoriesOfFinishedGoodsWorkInProgressAndStockInTrade", "in-gaap", "duration", "INR", "debit",
                         ["changes in inventories", "change in stock", "increase/decrease in stock",
                          "stock-in-trade", "and stock-in-trade", "finished goods work-in-progress"])
        self._add_mapping("EmployeeBenefitExpense", "in-gaap", "duration", "INR", "debit",
                         ["employee benefit expense", "employee benefits", "salaries", "staff cost"])
        self._add_mapping("FinanceCosts", "in-gaap", "duration", "INR", "debit",
                         ["finance costs", "finance cost", "interest expense", "borrowing costs"])
        self._add_mapping("DepreciationDepletionAndAmortisationExpense", "in-gaap", "duration", "INR", "debit",
                         ["depreciation", "depreciation expense", "depreciation and amortization",
                          "depreciation and amortisation"])
        self._add_mapping("OtherExpenses", "in-gaap", "duration", "INR", "debit",
                         ["other expenses"])
        self._add_mapping("Expenses", "in-gaap", "duration", "INR", "debit",
                         ["total expenses", "expenses"])
        
        # Profit & Loss - Profit
        self._add_mapping("ProfitBeforeExceptionalItemsAndTax", "in-gaap", "duration", "INR", "credit",
                         ["profit before exceptional items", "profit before exceptional"])
        self._add_mapping("ExceptionalItems", "in-gaap", "duration", "INR", "debit",
                         ["exceptional items", "exceptional item"])
        self._add_mapping("ProfitBeforeTax", "in-gaap", "duration", "INR", "credit",
                         ["profit before tax", "pbt", "profit before taxation"])
        self._add_mapping("CurrentTax", "in-gaap", "duration", "INR", "debit",
                         ["current tax", "current tax expense"])
        self._add_mapping("DeferredTax", "in-gaap", "duration", "INR", "debit",
                         ["deferred tax", "deferred tax expense"])
        self._add_mapping("TaxExpense", "in-gaap", "duration", "INR", "debit",
                         ["tax expense", "income tax expense"])
        self._add_mapping("ProfitLossForPeriod", "in-gaap", "duration", "INR", "credit",
                         ["profit for the year", "net profit", "profit after tax", "pat",
                          "profit for the period", "profit / (loss) for the period",
                          "profit/(loss) for the period", "profit loss for the period"])
        
        # EPS
        self._add_mapping("BasicEarningPerEquityShare", "in-gaap", "duration", "INRPerShare", "credit",
                         ["basic eps", "basic earnings per share"])
        self._add_mapping("DilutedEarningsPerEquityShare", "in-gaap", "duration", "INRPerShare", "credit",
                         ["diluted eps", "diluted earnings per share"])
        
        # Cash Flow - Activity totals
        self._add_mapping("CashFlowsFromUsedInOperatingActivities", "in-gaap", "duration", "INR", "",
                         ["cash flows from operating activities", "net cash from operating",
                          "cash generated from operations", "net cash generated from operating activities",
                          "net cash generated from/ (used in) operating activities",
                          "net cash from/ (used in) operating activities"])
        self._add_mapping("CashFlowsFromUsedInInvestingActivities", "in-gaap", "duration", "INR", "",
                         ["cash flows from investing activities", "net cash used in investing",
                          "net cash from investing activities",
                          "net cash generated from/ ( used in) investing activities",
                          "net cash generated from/ (used in) investing activities",
                          "net cash from/ (used in) investing activities"])
        self._add_mapping("CashFlowsFromUsedInFinancingActivities", "in-gaap", "duration", "INR", "",
                         ["cash flows from financing activities", "net cash from financing",
                          "net cash used in financing activities",
                          "net cash generated from/ (used in) financing activities",
                          "net cash from/ (used in) financing activities"])
        self._add_mapping("NetIncreaseDecreaseInCashAndCashEquivalents", "in-gaap", "duration", "INR", "",
                         ["net increase in cash", "increase/decrease in cash",
                          "net increase/(decrease) in cash", "net change in cash",
                          "net increase in cash and cash equivalents"])

        # Cash Flow - Operating adjustments (these MUST NOT use BS element names)
        self._add_mapping("AdjustmentForDecreaseIncreaseInInventories", "in-gaap", "duration", "INR", "",
                         ["movement in inventories", "decrease/(increase) in inventories",
                          "adjustments for decrease increase in inventories",
                          "(increase)/decrease in inventories"])
        self._add_mapping("AdjustmentForDecreaseIncreaseInTradeReceivables", "in-gaap", "duration", "INR", "",
                         ["movement in trade receivables", "decrease/(increase) in trade receivables",
                          "adjustments for decrease increase in trade receivables",
                          "(increase)/decrease in trade receivables"])
        self._add_mapping("AdjustmentForIncreaseDecreaseInTradePayables", "in-gaap", "duration", "INR", "",
                         ["movement in trade payables", "increase/(decrease) in trade payables",
                          "adjustments for increase decrease in trade payables",
                          "(increase)/decrease in trade payables"])
        self._add_mapping("AdjustmentForDecreaseIncreaseInOtherCurrentAssets", "in-gaap", "duration", "INR", "",
                         ["movement in other current assets", "decrease/(increase) in other current assets",
                          "(increase)/decrease in other current assets"])
        self._add_mapping("AdjustmentForIncreaseDecreaseInOtherCurrentLiabilities", "in-gaap", "duration", "INR", "",
                         ["movement in other current liabilities", "increase/(decrease) in other current liabilities"])
        self._add_mapping("AdjustmentForDepreciationAndAmortisation", "in-gaap", "duration", "INR", "",
                         ["depreciation and amortisation expense", "depreciation & amortisation",
                          "depreciation and amortization expense"])
        self._add_mapping("InterestPaidClassifiedAsOperatingActivities", "in-gaap", "duration", "INR", "debit",
                         ["interest paid"])
        self._add_mapping("InterestReceivedClassifiedAsOperatingActivities", "in-gaap", "duration", "INR", "credit",
                         ["interest received"])
        self._add_mapping("IncomeTaxesPaidRefundClassifiedAsOperatingActivities", "in-gaap", "duration", "INR", "debit",
                         ["income tax paid", "taxes paid"])
        self._add_mapping("ProceedsFromBorrowings", "in-gaap", "duration", "INR", "credit",
                         ["proceeds from borrowings", "proceeds from long-term borrowings"])
        self._add_mapping("RepaymentsOfBorrowings", "in-gaap", "duration", "INR", "debit",
                         ["repayment of borrowings", "repayment of long-term borrowings"])
        self._add_mapping("ProceedsFromIssuanceOfShareCapital", "in-gaap", "duration", "INR", "credit",
                         ["proceeds from issue of share capital", "issue of equity shares"])
        self._add_mapping("AdjustmentForIncreaseDecreaseInLongTermBorrowings", "in-gaap", "duration", "INR", "",
                         ["movement in long term borrowings", "movement in long-term borrowings"])
        self._add_mapping("AdjustmentForIncreaseDecreaseInShortTermBorrowings", "in-gaap", "duration", "INR", "",
                         ["movement in short term borrowings", "movement in short-term borrowings"])

        # Cash Flow - Cash equivalents lines (NOT BS CashAndBankBalances)
        self._add_mapping("CashAndCashEquivalentsAtEndOfPeriod", "in-gaap", "duration", "INR", "",
                         ["cash and cash equivalents at the end", "closing cash and cash equivalents",
                          "cash and cash equivalents at end of period"])
        self._add_mapping("CashAndCashEquivalentsAtBeginningOfPeriod", "in-gaap", "duration", "INR", "",
                         ["cash and cash equivalents at the beginning", "opening cash and cash equivalents",
                          "cash and cash equivalents at beginning of period"])
        self._add_mapping("CashOnHand", "in-gaap", "duration", "INR", "",
                         ["cash in hand", "cash on hand"])
        self._add_mapping("BalancesWithBanks", "in-gaap", "duration", "INR", "",
                         ["balances with banks", "bank balances"])
        
        # Share Capital Details
        self._add_mapping("NumberOfSharesAuthorised", "in-gaap", "instant", "shares", "",
                         ["authorized shares", "authorised shares"])
        self._add_mapping("NumberOfSharesIssued", "in-gaap", "instant", "shares", "",
                         ["issued shares", "shares issued"])
        self._add_mapping("NumberOfSharesSubscribedAndFullyPaid", "in-gaap", "instant", "shares", "",
                         ["subscribed and fully paid", "paid up shares"])
        self._add_mapping("NominalValueOfPerEquityShare", "in-gaap", "duration", "INRPerShare", "",
                         ["face value", "nominal value", "par value"])
    
    def _add_mapping(self, element: str, namespace: str, period_type: str, 
                     unit: str, balance: str, patterns: List[str]):
        """Add a mapping to both direct and pattern lists."""
        mapping = ElementMapping(
            element=element,
            namespace=namespace,
            period_type=period_type,
            unit=unit,
            balance=balance,
            patterns=patterns
        )
        
        # Direct mapping by element name
        self.direct_mappings[element.lower()] = mapping
        self.direct_mappings[f"{namespace}:{element}".lower()] = mapping
        
        # Pattern mappings
        for pattern in patterns:
            regex = re.compile(re.escape(pattern), re.IGNORECASE)
            self.pattern_mappings.append((regex, mapping, len(pattern)))
    
    def load_mappings(self, file_path: Union[str, Path]):
        """Load additional mappings from JSON file."""
        path = Path(file_path)
        if not path.exists():
            return
        
        with open(path, 'r') as f:
            data = json.load(f)
        
        for item in data.get("mappings", []):
            self._add_mapping(
                element=item["element"],
                namespace=item.get("namespace", "in-gaap"),
                period_type=item.get("period_type", "instant"),
                unit=item.get("unit", "INR"),
                balance=item.get("balance", ""),
                patterns=item.get("patterns", [])
            )
    
    def map_element(self, element_or_description: str) -> Optional[ElementMapping]:
        """
        Map an element name or description to XBRL element.
        
        Args:
            element_or_description: Either an XBRL element name or a description
        
        Returns:
            ElementMapping if found, None otherwise
        """
        text = element_or_description.strip()
        text_lower = text.lower()
        
        # Check direct mappings first
        if text_lower in self.direct_mappings:
            return self.direct_mappings[text_lower]
        
        # Check if it's already a valid element (has namespace prefix)
        if ":" in text:
            prefix, local = text.split(":", 1)
            if prefix in ["in-gaap", "in-ca"]:
                return ElementMapping(
                    element=local,
                    namespace=prefix
                )
        
        # Check pattern mappings (sorted longest-first for specificity)
        for pattern, mapping, _len in self.pattern_mappings:
            if pattern.search(text):
                return mapping
        
        return None
    
    def get_element_name(self, element_or_description: str) -> Optional[str]:
        """
        Get the full XBRL element name.
        
        Args:
            element_or_description: Element name or description
        
        Returns:
            Full element name (e.g., "in-gaap:ShareCapital") or None
        """
        mapping = self.map_element(element_or_description)
        if mapping:
            return mapping.get_full_element()
        return None
    
    def get_period_type(self, element: str) -> str:
        """Get the period type (instant/duration) for an element."""
        mapping = self.map_element(element)
        if mapping:
            return mapping.period_type
        return "instant"  # Default
    
    def get_unit(self, element: str) -> str:
        """Get the unit type for an element."""
        mapping = self.map_element(element)
        if mapping:
            return mapping.unit
        return "INR"  # Default
    
    def validate_element(self, element: str) -> bool:
        """Check if an element is recognized."""
        return self.map_element(element) is not None


def save_default_mappings(output_path: Union[str, Path]):
    """Save default mappings to a JSON file for reference/editing."""
    mapper = ElementMapper()
    
    mappings = []
    seen = set()
    
    for key, mapping in mapper.direct_mappings.items():
        if ":" not in key and mapping.element not in seen:
            seen.add(mapping.element)
            mappings.append({
                "element": mapping.element,
                "namespace": mapping.namespace,
                "period_type": mapping.period_type,
                "unit": mapping.unit,
                "balance": mapping.balance,
                "patterns": mapping.patterns or []
            })
    
    with open(output_path, 'w') as f:
        json.dump({"mappings": mappings}, f, indent=2)

"""
Business Rules Validator

Validates XBRL facts against business rules and mandatory element requirements.
"""

from typing import List, Dict, Optional, Set, Tuple
from decimal import Decimal
from dataclasses import dataclass
from enum import Enum

from ..models.fact import XBRLFact


class Severity(str, Enum):
    """Validation error severity."""
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass
class ValidationError:
    """Represents a validation error or warning."""
    code: str
    message: str
    severity: Severity
    element: Optional[str] = None
    context: Optional[str] = None
    details: Optional[Dict] = None


class BusinessRulesValidator:
    """
    Validates XBRL facts against business rules.
    
    Rules include:
    - Balance sheet equation (Assets = Equity + Liabilities)
    - Mandatory elements check
    - Cross-element consistency
    - Value range checks
    """
    
    # Mandatory elements for all filings
    MANDATORY_ELEMENTS = {
        # Company identification
        "in-ca:CorporateIdentityNumber",
        "in-ca:NameOfCompany",
        "in-ca:RegistrationDate",
        "in-ca:CategoryOrSubcategoryOfCompany",
        "in-ca:AddressOfRegisteredOfficeOfCompany",
        "in-ca:DateOfStartOfReportingPeriod",
        "in-ca:DateOfEndOfReportingPeriod",
        
        # Balance Sheet
        "in-gaap:ShareCapital",
        "in-gaap:ReservesAndSurplus",
        "in-gaap:ShareholdersFunds",
        "in-gaap:NoncurrentLiabilities",
        "in-gaap:CurrentLiabilities",
        "in-gaap:EquityAndLiabilities",
        "in-gaap:NoncurrentAssets",
        "in-gaap:CurrentAssets",
        "in-gaap:Assets",
        
        # Profit & Loss
        "in-gaap:Revenue",
        "in-gaap:Expenses",
        "in-gaap:ProfitBeforeTax",
        "in-gaap:TaxExpense",
        "in-gaap:ProfitLossForPeriod",
    }
    
    # Conditional mandatory elements (required if parent has value)
    CONDITIONAL_MANDATORY = {
        "in-gaap:TangibleAssets": ["in-gaap:DepreciationDepletionAndAmortisationExpense"],
        "in-gaap:LongTermBorrowings": ["in-gaap:FinanceCosts"],
        "in-gaap:ShortTermBorrowings": ["in-gaap:FinanceCosts"],
        "in-gaap:TradeReceivables": ["in-gaap:RevenueFromOperations"],
    }
    
    # Balance validation rules (sum equations)
    BALANCE_RULES = {
        "assets_liabilities": {
            "description": "Assets must equal Equity + Liabilities",
            "left": ["in-gaap:Assets"],
            "right": ["in-gaap:EquityAndLiabilities"],
            "tolerance": 1,
            "period_type": "instant"
        },
        "shareholders_funds": {
            "description": "Shareholders' Funds = Share Capital + Reserves",
            "left": ["in-gaap:ShareholdersFunds"],
            "right": ["in-gaap:ShareCapital", "in-gaap:ReservesAndSurplus"],
            "tolerance": 1,
            "period_type": "instant"
        },
        "revenue_total": {
            "description": "Total Revenue = Operating Revenue + Other Income",
            "left": ["in-gaap:Revenue"],
            "right": ["in-gaap:RevenueFromOperations", "in-gaap:OtherIncome"],
            "tolerance": 1,
            "period_type": "duration"
        },
        "current_assets": {
            "description": "Current Assets = Sum of components",
            "left": ["in-gaap:CurrentAssets"],
            "right": [
                "in-gaap:Inventories",
                "in-gaap:TradeReceivables",
                "in-gaap:CashAndBankBalances",
                "in-gaap:ShortTermLoansAndAdvances",
                "in-gaap:OtherCurrentAssets"
            ],
            "tolerance": 1,
            "optional_right": True,
            "period_type": "instant"
        },
    }
    
    def __init__(self, facts: List[XBRLFact], strict: bool = False):
        self.facts = facts
        self.strict = strict
        self.errors: List[ValidationError] = []
        
        # Build fact lookup
        self._fact_lookup: Dict[str, Dict[str, XBRLFact]] = {}
        for fact in facts:
            if fact.element not in self._fact_lookup:
                self._fact_lookup[fact.element] = {}
            self._fact_lookup[fact.element][fact.context_ref] = fact
    
    def validate_all(self) -> List[ValidationError]:
        """Run all validation rules."""
        self.errors = []
        
        self._validate_mandatory_elements()
        self._validate_balance_equations()
        self._validate_conditional_mandatory()
        self._validate_value_ranges()
        self._validate_sign_consistency()
        self._validate_temporal_consistency()
        
        return self.errors
    
    def _get_fact_value(
        self,
        element: str,
        context_pattern: str = "CY",
        period_type: str = None
    ) -> Optional[Decimal]:
        """Get fact value for element matching context pattern.

        Args:
            element: XBRL element name
            context_pattern: Context ID pattern to match (e.g. "CY")
            period_type: If "instant", only match I_ contexts; if "duration", only D_ contexts
        """
        if element not in self._fact_lookup:
            return None

        for ctx, fact in self._fact_lookup[element].items():
            if context_pattern in ctx:
                # Filter by period type if specified
                if period_type == "instant" and not ctx.startswith("I_"):
                    continue
                if period_type == "duration" and not ctx.startswith("D_"):
                    continue
                if isinstance(fact.value, (int, float, Decimal)):
                    return Decimal(str(fact.value))
                return None

        return None
    
    def _add_error(
        self,
        code: str,
        message: str,
        severity: Severity = Severity.ERROR,
        element: str = None,
        context: str = None,
        details: Dict = None
    ):
        """Add a validation error."""
        self.errors.append(ValidationError(
            code=code,
            message=message,
            severity=severity,
            element=element,
            context=context,
            details=details
        ))
    
    def _validate_mandatory_elements(self):
        """Check that all mandatory elements are present."""
        present_elements = set(self._fact_lookup.keys())
        
        for element in self.MANDATORY_ELEMENTS:
            if element not in present_elements:
                self._add_error(
                    code="MANDATORY_MISSING",
                    message=f"Mandatory element missing: {element}",
                    severity=Severity.ERROR,
                    element=element
                )
    
    def _validate_conditional_mandatory(self):
        """Check conditional mandatory elements."""
        for trigger, required in self.CONDITIONAL_MANDATORY.items():
            trigger_value = self._get_fact_value(trigger)
            
            if trigger_value and trigger_value != 0:
                for req_element in required:
                    if req_element not in self._fact_lookup:
                        self._add_error(
                            code="CONDITIONAL_MISSING",
                            message=f"Element {req_element} required when {trigger} has value",
                            severity=Severity.WARNING,
                            element=req_element
                        )
    
    def _validate_balance_equations(self):
        """Validate balance sheet and other equations."""
        for rule_name, rule in self.BALANCE_RULES.items():
            period_type = rule.get("period_type")

            # Get left side total
            left_total = Decimal(0)
            left_found = False

            for element in rule["left"]:
                value = self._get_fact_value(element, period_type=period_type)
                if value is not None:
                    left_total += value
                    left_found = True

            # Get right side total
            right_total = Decimal(0)
            right_found = False

            for element in rule["right"]:
                value = self._get_fact_value(element, period_type=period_type)
                if value is not None:
                    right_total += value
                    right_found = True
            
            # Skip if optional right and nothing found
            if rule.get("optional_right") and not right_found:
                continue
            
            # Skip if left side not found
            if not left_found:
                continue
            
            # Check balance
            tolerance = rule.get("tolerance", 0)
            difference = abs(left_total - right_total)
            
            if difference > tolerance:
                self._add_error(
                    code=f"BALANCE_{rule_name.upper()}",
                    message=f"{rule['description']}. Difference: {difference}",
                    severity=Severity.ERROR,
                    details={
                        "left_total": float(left_total),
                        "right_total": float(right_total),
                        "difference": float(difference)
                    }
                )
    
    def _validate_value_ranges(self):
        """Validate that values are within expected ranges."""
        for fact in self.facts:
            if fact.value is None or fact.is_nil:
                continue
            
            # Skip boolean values (bool is subclass of int in Python)
            if isinstance(fact.value, bool):
                continue
            
            if isinstance(fact.value, (int, float, Decimal)):
                try:
                    value = Decimal(str(fact.value))
                except Exception:
                    continue  # Skip if can't convert to Decimal
                
                # Check for negative values that should be positive
                positive_only_elements = {
                    "in-gaap:ShareCapital",
                    "in-gaap:NumberOfSharesIssued",
                    "in-gaap:NumberOfSharesAuthorised",
                }
                
                if fact.element in positive_only_elements and value < 0:
                    self._add_error(
                        code="NEGATIVE_VALUE",
                        message=f"Element {fact.element} should not have negative value",
                        severity=Severity.WARNING,
                        element=fact.element,
                        context=fact.context_ref
                    )
                
                # Check for unreasonably large values (potential data entry errors)
                if abs(value) > 10**15:  # Greater than 1000 trillion
                    self._add_error(
                        code="EXTREME_VALUE",
                        message=f"Element {fact.element} has unusually large value: {value}",
                        severity=Severity.WARNING,
                        element=fact.element,
                        context=fact.context_ref
                    )
    
    def _validate_sign_consistency(self):
        """Validate credit/debit sign consistency."""
        # Credit items should typically be positive (or represented as positive)
        # Debit items can be positive or negative based on context
        
        # Check that assets and liabilities have consistent signs
        assets = self._get_fact_value("in-gaap:Assets")
        liabilities = self._get_fact_value("in-gaap:EquityAndLiabilities")
        
        if assets is not None and liabilities is not None:
            if assets < 0 and liabilities > 0:
                self._add_error(
                    code="SIGN_INCONSISTENCY",
                    message="Assets are negative while Equity+Liabilities are positive",
                    severity=Severity.WARNING
                )
    
    def _validate_temporal_consistency(self):
        """Validate CY vs PY temporal consistency."""
        # Check that opening = previous closing for certain elements
        # This requires both CY and PY facts
        
        continuity_elements = [
            "in-gaap:ShareCapital",
            "in-gaap:ReservesAndSurplus",
        ]
        
        for element in continuity_elements:
            if element not in self._fact_lookup:
                continue
            
            cy_value = self._get_fact_value(element, "I_CY")
            py_value = self._get_fact_value(element, "I_PY")
            
            # Just informational - large changes might be intentional
            if cy_value is not None and py_value is not None:
                if py_value != 0:
                    change_pct = abs((cy_value - py_value) / py_value * 100)
                    
                    if change_pct > 100:  # More than 100% change
                        self._add_error(
                            code="LARGE_CHANGE",
                            message=f"Element {element} changed by {change_pct:.1f}% from PY to CY",
                            severity=Severity.INFO,
                            element=element,
                            details={
                                "cy_value": float(cy_value),
                                "py_value": float(py_value),
                                "change_percent": float(change_pct)
                            }
                        )
    
    def get_errors(self) -> List[ValidationError]:
        """Get all errors (ERROR severity)."""
        return [e for e in self.errors if e.severity == Severity.ERROR]
    
    def get_warnings(self) -> List[ValidationError]:
        """Get all warnings (WARNING severity)."""
        return [e for e in self.errors if e.severity == Severity.WARNING]
    
    def get_info(self) -> List[ValidationError]:
        """Get all info messages (INFO severity)."""
        return [e for e in self.errors if e.severity == Severity.INFO]
    
    def is_valid(self) -> bool:
        """Check if document passes validation (no errors)."""
        return len(self.get_errors()) == 0
    
    def get_summary(self) -> Dict:
        """Get validation summary."""
        return {
            "total_facts": len(self.facts),
            "unique_elements": len(self._fact_lookup),
            "errors": len(self.get_errors()),
            "warnings": len(self.get_warnings()),
            "info": len(self.get_info()),
            "is_valid": self.is_valid()
        }


def validate_facts(facts: List[XBRLFact], strict: bool = False) -> Tuple[bool, List[ValidationError]]:
    """
    Convenience function to validate facts.
    
    Args:
        facts: List of XBRL facts to validate
        strict: If True, warnings are treated as errors
    
    Returns:
        Tuple of (is_valid, list of errors)
    """
    validator = BusinessRulesValidator(facts, strict=strict)
    errors = validator.validate_all()
    
    is_valid = validator.is_valid()
    if strict:
        is_valid = len(validator.get_warnings()) == 0 and is_valid
    
    return is_valid, errors

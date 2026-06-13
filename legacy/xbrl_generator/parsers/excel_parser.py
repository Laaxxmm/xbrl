"""
Excel Parser for Financial Data

Parses financial data from standardized Excel templates.
Supports multiple sheet formats and handles various data types.
"""

import re
from pathlib import Path
from typing import Dict, List, Optional, Union, Any
from decimal import Decimal, InvalidOperation
from datetime import datetime

import pandas as pd
from openpyxl import load_workbook

from ..models.fact import (
    XBRLFact, FactType,
    create_monetary_fact, create_shares_fact, create_per_share_fact,
    create_pure_fact, create_boolean_fact, create_text_fact
)


class FinancialDataRow:
    """Represents a single row of financial data."""
    
    def __init__(
        self,
        xbrl_element: str,
        description: str,
        cy_value: Any,
        py_value: Any = None,
        ppy_value: Any = None,
        period_type: str = "instant",
        unit: str = "INR",
        note_ref: str = "",
        dimension_info: Dict = None
    ):
        self.xbrl_element = xbrl_element
        self.description = description
        self.cy_value = self._parse_value(cy_value)
        self.py_value = self._parse_value(py_value)
        self.ppy_value = self._parse_value(ppy_value)
        self.period_type = period_type.lower() if period_type else "instant"
        self.unit = unit.upper() if unit else "INR"
        self.note_ref = note_ref
        self.dimension_info = dimension_info or {}
    
    def _parse_value(self, value: Any) -> Optional[Union[Decimal, bool, str]]:
        """Parse a cell value into appropriate type."""
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return None
        
        if isinstance(value, bool):
            return value
        
        if isinstance(value, str):
            value = value.strip()
            if value == "" or value.lower() in ["nil", "n/a", "-", "na"]:
                return None
            # Check for boolean strings
            if value.lower() in ["true", "yes", "y"]:
                return True
            if value.lower() in ["false", "no", "n"]:
                return False
            # Try to parse as number
            try:
                # Remove commas and spaces
                clean = re.sub(r'[,\s]', '', value)
                # Handle parentheses for negative numbers
                if clean.startswith('(') and clean.endswith(')'):
                    clean = '-' + clean[1:-1]
                return Decimal(clean)
            except (InvalidOperation, ValueError):
                return value  # Keep as string
        
        if isinstance(value, (int, float)):
            if isinstance(value, float) and value != value:  # NaN check
                return None
            return Decimal(str(value))
        
        return value
    
    def get_fact_type(self) -> FactType:
        """Determine the fact type based on unit and element."""
        unit_lower = self.unit.lower()
        
        if unit_lower == "inr":
            return FactType.MONETARY
        elif unit_lower == "shares":
            return FactType.SHARES
        elif unit_lower in ["inrpershare", "inr/share", "per_share"]:
            return FactType.PER_SHARE
        elif unit_lower in ["pure", "percentage", "ratio", "%"]:
            return FactType.PURE
        elif isinstance(self.cy_value, bool):
            return FactType.BOOLEAN
        else:
            return FactType.STRING


class ExcelParser:
    """Parser for financial data Excel files."""
    
    # Standard sheet names to look for
    SHEET_MAPPINGS = {
        "balance_sheet": ["Balance Sheet", "Balance_Sheet", "BS", "Statement of Financial Position", "BalanceSheet"],
        "profit_loss": ["Profit & Loss", "Profit_Loss", "P&L", "PL", "Statement of Profit and Loss", "Income Statement"],
        "cash_flow": ["Cash Flow", "Cash_Flow", "CF", "Cash Flow Statement", "Statement of Cash Flows"],
        "notes": ["Notes", "Notes_Details", "Notes to Accounts", "Schedules"],
        "fixed_assets": ["Fixed Assets", "Fixed_Assets", "PPE", "Property Plant Equipment", "Tangible Assets"],
        "share_capital": ["Share Capital", "Share_Capital", "Shares", "Equity"],
        "borrowings": ["Borrowings", "Loans", "Debt"],
        "disclosures": ["Disclosures", "Text Blocks", "Narratives"],
    }
    
    # Standard column names
    COLUMN_MAPPINGS = {
        "element": ["XBRL_Element", "Element", "Tag", "XBRL Tag", "element_name"],
        "description": ["Description", "Particulars", "Line Item", "Item", "desc"],
        "cy_value": ["CY_Value", "Current Year", "CY", "FY2024-25", "Amount_CY", "current_year_value"],
        "py_value": ["PY_Value", "Previous Year", "PY", "FY2023-24", "Amount_PY", "previous_year_value"],
        "ppy_value": ["PPY_Value", "PPY", "FY2022-23", "Amount_PPY"],
        "period_type": ["Period_Type", "Period", "Type", "Instant/Duration"],
        "unit": ["Unit", "UOM", "Unit of Measure"],
        "note_ref": ["Note_Ref", "Note", "Reference", "Ref"],
    }
    
    def __init__(self, file_path: Union[str, Path]):
        self.file_path = Path(file_path)
        self.workbook = None
        self.sheets = {}
        self._load_workbook()
    
    def _load_workbook(self):
        """Load the Excel workbook."""
        if not self.file_path.exists():
            raise FileNotFoundError(f"Excel file not found: {self.file_path}")
        
        self.workbook = load_workbook(self.file_path, data_only=True)
        
        # Map sheet names
        for sheet_name in self.workbook.sheetnames:
            for category, patterns in self.SHEET_MAPPINGS.items():
                if any(p.lower() in sheet_name.lower() for p in patterns):
                    self.sheets[category] = sheet_name
                    break
    
    def _find_column(self, df: pd.DataFrame, column_type: str) -> Optional[str]:
        """Find a column by matching against known patterns."""
        patterns = self.COLUMN_MAPPINGS.get(column_type, [])
        
        for col in df.columns:
            col_lower = str(col).lower().strip()
            for pattern in patterns:
                if pattern.lower() in col_lower or col_lower in pattern.lower():
                    return col
        
        return None
    
    def _read_sheet(self, sheet_name: str) -> pd.DataFrame:
        """Read a sheet into a DataFrame."""
        df = pd.read_excel(self.file_path, sheet_name=sheet_name, engine='openpyxl')
        
        # Clean column names
        df.columns = [str(c).strip() for c in df.columns]
        
        # Drop completely empty rows
        df = df.dropna(how='all')
        
        return df
    
    def parse_standard_sheet(self, sheet_category: str) -> List[FinancialDataRow]:
        """
        Parse a standard financial statement sheet.
        
        Args:
            sheet_category: One of 'balance_sheet', 'profit_loss', 'cash_flow', etc.
        
        Returns:
            List of FinancialDataRow objects
        """
        if sheet_category not in self.sheets:
            return []
        
        sheet_name = self.sheets[sheet_category]
        df = self._read_sheet(sheet_name)
        
        # Find columns
        element_col = self._find_column(df, "element")
        desc_col = self._find_column(df, "description")
        cy_col = self._find_column(df, "cy_value")
        py_col = self._find_column(df, "py_value")
        ppy_col = self._find_column(df, "ppy_value")
        period_col = self._find_column(df, "period_type")
        unit_col = self._find_column(df, "unit")
        note_col = self._find_column(df, "note_ref")
        
        if not element_col and not desc_col:
            raise ValueError(f"Cannot find element or description column in {sheet_name}")
        
        rows = []
        for _, row in df.iterrows():
            element = row.get(element_col, "") if element_col else ""
            description = row.get(desc_col, "") if desc_col else ""
            
            # Skip empty rows
            if not element and not description:
                continue
            
            cy_value = row.get(cy_col) if cy_col else None
            py_value = row.get(py_col) if py_col else None
            ppy_value = row.get(ppy_col) if ppy_col else None
            period_type = row.get(period_col, "instant") if period_col else "instant"
            unit = row.get(unit_col, "INR") if unit_col else "INR"
            note_ref = row.get(note_col, "") if note_col else ""
            
            data_row = FinancialDataRow(
                xbrl_element=str(element) if element else "",
                description=str(description) if description else "",
                cy_value=cy_value,
                py_value=py_value,
                ppy_value=ppy_value,
                period_type=str(period_type) if period_type else "instant",
                unit=str(unit) if unit else "INR",
                note_ref=str(note_ref) if note_ref else ""
            )
            rows.append(data_row)
        
        return rows
    
    def parse_fixed_assets(self) -> List[Dict]:
        """
        Parse fixed assets / PPE schedule.
        
        Returns:
            List of dictionaries with PPE details
        """
        if "fixed_assets" not in self.sheets:
            return []
        
        df = self._read_sheet(self.sheets["fixed_assets"])
        
        assets = []
        for _, row in df.iterrows():
            asset = {
                "asset_class": row.get("Asset_Class", row.get("Particulars", "")),
                "xbrl_member": row.get("XBRL_Member", ""),
                "gross_opening_cy": row.get("Gross_Opening_CY", row.get("Gross_Opening", 0)),
                "gross_opening_py": row.get("Gross_Opening_PY", 0),
                "additions_cy": row.get("Additions_CY", row.get("Additions", 0)),
                "additions_py": row.get("Additions_PY", 0),
                "disposals_cy": row.get("Disposals_CY", row.get("Disposals", 0)),
                "disposals_py": row.get("Disposals_PY", 0),
                "gross_closing_cy": row.get("Gross_Closing_CY", row.get("Gross_Closing", 0)),
                "gross_closing_py": row.get("Gross_Closing_PY", 0),
                "dep_opening_cy": row.get("Dep_Opening_CY", row.get("Acc_Dep_Opening", 0)),
                "dep_opening_py": row.get("Dep_Opening_PY", 0),
                "dep_charge_cy": row.get("Dep_Charge_CY", row.get("Depreciation", 0)),
                "dep_charge_py": row.get("Dep_Charge_PY", 0),
                "dep_closing_cy": row.get("Dep_Closing_CY", row.get("Acc_Dep_Closing", 0)),
                "dep_closing_py": row.get("Dep_Closing_PY", 0),
                "net_closing_cy": row.get("Net_Closing_CY", row.get("Net_Block", 0)),
                "net_closing_py": row.get("Net_Closing_PY", 0),
            }
            
            if asset["asset_class"]:
                assets.append(asset)
        
        return assets
    
    def parse_all(self) -> Dict[str, List[FinancialDataRow]]:
        """
        Parse all available sheets.
        
        Returns:
            Dictionary mapping sheet category to list of data rows
        """
        result = {}
        
        for category in self.sheets.keys():
            if category in ["fixed_assets"]:
                # Special handling for fixed assets
                continue
            
            try:
                rows = self.parse_standard_sheet(category)
                if rows:
                    result[category] = rows
            except Exception as e:
                print(f"Warning: Could not parse {category}: {e}")
        
        return result
    
    def get_available_sheets(self) -> List[str]:
        """Get list of available sheet categories."""
        return list(self.sheets.keys())
    
    def close(self):
        """Close the workbook."""
        if self.workbook:
            self.workbook.close()


def create_excel_template(output_path: Union[str, Path]):
    """
    Create a blank Excel template for financial data input.
    
    Args:
        output_path: Path to save the template
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    
    wb = Workbook()
    
    # Header style
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    
    def create_sheet(name: str, columns: List[str], sample_rows: List[List]):
        ws = wb.create_sheet(name)
        
        # Headers
        for col, header in enumerate(columns, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")
        
        # Sample data
        for row_num, row_data in enumerate(sample_rows, 2):
            for col, value in enumerate(row_data, 1):
                ws.cell(row=row_num, column=col, value=value)
        
        # Adjust column widths
        for col in range(1, len(columns) + 1):
            ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = 20
    
    # Balance Sheet
    create_sheet(
        "Balance Sheet",
        ["XBRL_Element", "Description", "Note_Ref", "CY_Value", "PY_Value", "Period_Type", "Unit"],
        [
            ["in-gaap:ShareCapital", "Share capital", "3", 51000000, 51000000, "instant", "INR"],
            ["in-gaap:ReservesAndSurplus", "Reserves and surplus", "4", 41000000, 29000000, "instant", "INR"],
            ["in-gaap:ShareholdersFunds", "Shareholders' funds", "", 92000000, 80000000, "instant", "INR"],
            ["in-gaap:LongTermBorrowings", "Long-term borrowings", "5", 13000000, 48000000, "instant", "INR"],
        ]
    )
    
    # Profit & Loss
    create_sheet(
        "Profit & Loss",
        ["XBRL_Element", "Description", "Note_Ref", "CY_Value", "PY_Value", "Period_Type", "Unit"],
        [
            ["in-gaap:RevenueFromSaleOfProducts", "Revenue from sale of products", "16", 2400000000, 2464000000, "duration", "INR"],
            ["in-gaap:OtherIncome", "Other income", "17", 6800000, 1600000, "duration", "INR"],
            ["in-gaap:Revenue", "Total revenue", "", 2406800000, 2465600000, "duration", "INR"],
        ]
    )
    
    # Cash Flow
    create_sheet(
        "Cash Flow",
        ["XBRL_Element", "Description", "CY_Value", "PY_Value", "Period_Type", "Unit"],
        [
            ["in-gaap:CashFlowsFromUsedInOperatingActivities", "Cash flows from operating activities", -519000000, -127000000, "duration", "INR"],
            ["in-gaap:CashFlowsFromUsedInInvestingActivities", "Cash flows from investing activities", -44000000, 20000000, "duration", "INR"],
        ]
    )
    
    # Fixed Assets
    create_sheet(
        "Fixed Assets",
        ["Asset_Class", "XBRL_Member", "Gross_Opening", "Additions", "Disposals", "Gross_Closing", 
         "Dep_Opening", "Dep_Charge", "Dep_Closing", "Net_Block"],
        [
            ["Plant & Equipment", "PlantAndEquipmentMember", 34595227, 34203186, 0, 68798413, 
             1741551, 4590775, 6332326, 62466087],
        ]
    )
    
    # Disclosures
    create_sheet(
        "Disclosures",
        ["Disclosure_Type", "XBRL_Element", "Content"],
        [
            ["Accounting Policies", "in-gaap:DisclosureOfAccountingPoliciesExplanatoryTextBlock", 
             "The financial statements are prepared under historical cost convention..."],
        ]
    )
    
    # Remove default sheet
    if "Sheet" in wb.sheetnames:
        del wb["Sheet"]
    
    wb.save(output_path)
    wb.close()

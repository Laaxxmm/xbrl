"""
Smart Excel Parser for real CA-prepared Indian financial statements.
Auto-detects sheet types, columns, and extracts financial data.
"""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union
from dataclasses import dataclass, field
from openpyxl import load_workbook


# Import from existing modules
from .excel_parser import FinancialDataRow
from ..mappers.element_mapper import ElementMapper


def detect_excel_format(file_path: Union[str, Path]) -> str:
    """Detect if Excel file is template format or real financial statements.
    Returns 'template' or 'real_fs'.
    """
    wb = load_workbook(str(file_path), data_only=True, read_only=True)
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            # Check first 5 rows for "XBRL_Element" column header -> template
            for row in ws.iter_rows(min_row=1, max_row=5, max_col=20, values_only=False):
                for cell in row:
                    val = cell.value
                    if val and isinstance(val, str):
                        val_lower = val.strip().lower()
                        if val_lower in ("xbrl_element", "element", "xbrl tag", "element_name"):
                            return "template"

        # Check for CIN pattern or typical CA headers in first 10 rows
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            for row in ws.iter_rows(min_row=1, max_row=10, max_col=10, values_only=True):
                for val in row:
                    if val and isinstance(val, str):
                        # CIN pattern: L/U followed by digits and letters
                        if re.search(r'[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}', val):
                            return "real_fs"
                        low = val.lower()
                        if any(kw in low for kw in [
                            "balance sheet as at",
                            "statement of profit",
                            "cash flow statement",
                            "amount in",
                            "equity and liabilities",
                        ]):
                            return "real_fs"

        return "real_fs"  # default to real_fs if no template markers found
    finally:
        wb.close()


@dataclass
class SheetClassification:
    sheet_name: str
    sheet_type: str  # "balance_sheet", "profit_loss", "cash_flow", "fixed_assets", "unknown"
    confidence: float  # 0.0 to 1.0


@dataclass
class ColumnLayout:
    header_row: int
    data_start_row: int
    particulars_col: int  # 1-indexed column number
    cy_col: int
    py_col: int
    note_col: Optional[int] = None


@dataclass
class ExtractionReport:
    format_detected: str
    sheets_found: List[SheetClassification] = field(default_factory=list)
    total_items_extracted: int = 0
    total_items_mapped: int = 0
    total_items_unmapped: int = 0
    unmapped_items: List[Dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    amount_multiplier: float = 1.0


class SheetDetector:
    """Classifies Excel sheets by content."""

    # Tab name patterns
    TAB_PATTERNS = {
        "balance_sheet": ["bs", "balance sheet", "balance_sheet", "statement of financial position"],
        "profit_loss": ["pl", "p&l", "profit", "income statement", "statement of profit"],
        "cash_flow": ["cfs", "cf", "cash flow", "cash_flow"],
        "fixed_assets": ["dep comp", "fixed asset", "ppe", "property plant", "schedule of fixed"],
    }

    # Content signature phrases (found in first 15 rows)
    CONTENT_SIGNATURES = {
        "balance_sheet": [
            "equity and liabilities", "shareholders' funds", "shareholder",
            "total assets", "balance sheet as at", "non-current assets",
        ],
        "profit_loss": [
            "revenue from operations", "profit before tax", "total expenses",
            "employee benefit", "statement of profit", "finance cost", "depreciation",
        ],
        "cash_flow": [
            "operating activities", "investing activities", "financing activities",
            "cash flow statement", "working capital",
        ],
        "fixed_assets": [
            "gross block", "depreciation block", "net block",
            "accumulated depreciation", "opening wdv", "closing wdv",
        ],
    }

    def classify_sheets(self, workbook) -> List[SheetClassification]:
        """Classify all sheets in the workbook.

        Uses a two-pass approach: first score all sheets for all types,
        then greedily assign the best sheet for each type.
        """
        # Phase 1: Score every sheet for every type
        all_scores = {}  # sheet_name -> {type -> score}
        for sheet_name in workbook.sheetnames:
            all_scores[sheet_name] = self._score_sheet(workbook, sheet_name)

        # Phase 2: Greedy assignment — pick highest-scoring (sheet, type) pairs
        used_types = set()
        used_sheets = set()
        assignments = {}  # sheet_name -> (type, score)

        # Build flat list of (score, sheet_name, type) and sort descending
        candidates = []
        for sheet_name, type_scores in all_scores.items():
            for stype, score in type_scores.items():
                if score >= 0.15:
                    candidates.append((score, sheet_name, stype))
        candidates.sort(reverse=True)

        for score, sheet_name, stype in candidates:
            if stype in used_types or sheet_name in used_sheets:
                continue
            assignments[sheet_name] = (stype, score)
            used_types.add(stype)
            used_sheets.add(sheet_name)

        # Build result list preserving original sheet order
        results = []
        for sheet_name in workbook.sheetnames:
            if sheet_name in assignments:
                stype, score = assignments[sheet_name]
                results.append(SheetClassification(
                    sheet_name=sheet_name, sheet_type=stype, confidence=min(1.0, score)
                ))
            else:
                results.append(SheetClassification(
                    sheet_name=sheet_name, sheet_type="unknown", confidence=0.0
                ))

        return results

    def _score_sheet(self, workbook, sheet_name: str) -> Dict[str, float]:
        """Score a single sheet for all possible types. Returns {type: score}."""
        scores: Dict[str, float] = {
            "balance_sheet": 0.0,
            "profit_loss": 0.0,
            "cash_flow": 0.0,
            "fixed_assets": 0.0,
        }

        name_lower = sheet_name.strip().lower()

        # Phase 1: Tab name matching (worth up to 0.6)
        for sheet_type, patterns in self.TAB_PATTERNS.items():
            for pattern in patterns:
                if name_lower == pattern:
                    scores[sheet_type] += 0.6
                elif pattern in name_lower:
                    if len(pattern) >= 4:
                        scores[sheet_type] += 0.4
                    else:
                        scores[sheet_type] += 0.2

        # Phase 2: Content signature scanning (worth up to 0.5)
        ws = workbook[sheet_name]
        content_text = ""
        for row in ws.iter_rows(min_row=1, max_row=20, max_col=15, values_only=True):
            for val in row:
                if val and isinstance(val, str):
                    content_text += " " + val.lower()

        for sheet_type, signatures in self.CONTENT_SIGNATURES.items():
            matches = 0
            for sig in signatures:
                if sig in content_text:
                    matches += 1
            if matches > 0:
                scores[sheet_type] += min(0.5, matches * 0.15)

        return scores


class ColumnDetector:
    """Finds header row, data columns in a financial statement sheet."""

    # Patterns for identifying header rows
    DATE_PATTERNS = [
        r"31\s*(st)?\s*march",
        r"as\s*at",
        r"for\s*the\s*year",
        r"figures?\s*(as\s*at|for)",
        r"20\d{2}-\d{2}",
        r"20\d{2}",
        r"current\s*year",
        r"previous\s*year",
    ]

    def detect_layout(self, ws, sheet_type: str) -> Optional[ColumnLayout]:
        """Detect column layout for a financial statement sheet."""
        # Step 1: Find the header row by scanning rows 1-15
        header_row = None
        header_cols_with_dates = []

        for row_num in range(1, min(16, ws.max_row + 1)):
            date_cols = []
            for col_num in range(1, min(20, ws.max_column + 1)):
                val = ws.cell(row=row_num, column=col_num).value
                if val and isinstance(val, str):
                    val_lower = val.lower()
                    for pattern in self.DATE_PATTERNS:
                        if re.search(pattern, val_lower):
                            date_cols.append(col_num)
                            break
            if len(date_cols) >= 2:
                header_row = row_num
                header_cols_with_dates = date_cols
                break

        if header_row is None:
            # Fallback: look for "Particulars" header
            for row_num in range(1, min(16, ws.max_row + 1)):
                for col_num in range(1, min(20, ws.max_column + 1)):
                    val = ws.cell(row=row_num, column=col_num).value
                    if val and isinstance(val, str) and "particular" in val.lower():
                        header_row = row_num
                        break
                if header_row:
                    break

        if header_row is None:
            return None

        # Step 2: Find particulars column (the column with "Particulars" text in header row, or most text below)
        particulars_col = None
        for col_num in range(1, min(20, ws.max_column + 1)):
            val = ws.cell(row=header_row, column=col_num).value
            if val and isinstance(val, str) and "particular" in val.lower():
                particulars_col = col_num
                break

        if particulars_col is None:
            # Find column with most text content in rows below header
            text_counts = {}
            for col_num in range(1, min(20, ws.max_column + 1)):
                count = 0
                for row_num in range(header_row + 1, min(header_row + 30, ws.max_row + 1)):
                    val = ws.cell(row=row_num, column=col_num).value
                    if val and isinstance(val, str) and len(val.strip()) > 2:
                        count += 1
                text_counts[col_num] = count
            if text_counts:
                particulars_col = max(text_counts, key=text_counts.get)

        if particulars_col is None:
            return None

        # Step 3: Identify CY and PY columns from the date header columns
        cy_col = None
        py_col = None

        if header_cols_with_dates:
            # Extract years from each date column header
            col_years = []
            for col_num in header_cols_with_dates:
                val = str(ws.cell(row=header_row, column=col_num).value)
                # Find 4-digit years
                years = re.findall(r'20\d{2}', val)
                max_year = max(int(y) for y in years) if years else 0
                col_years.append((col_num, max_year))

            if len(col_years) >= 2:
                col_years.sort(key=lambda x: x[1], reverse=True)
                cy_col = col_years[0][0]
                py_col = col_years[1][0]
            elif len(col_years) == 1:
                cy_col = col_years[0][0]

        # If we still don't have CY/PY, find numeric columns near particulars_col
        if cy_col is None or py_col is None:
            numeric_cols = []
            for col_num in range(particulars_col + 1, min(20, ws.max_column + 1)):
                num_count = 0
                for row_num in range(header_row + 1, min(header_row + 20, ws.max_row + 1)):
                    val = ws.cell(row=row_num, column=col_num).value
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        num_count += 1
                if num_count >= 2:
                    numeric_cols.append(col_num)

            if cy_col is None and len(numeric_cols) >= 1:
                cy_col = numeric_cols[0]
            if py_col is None and len(numeric_cols) >= 2:
                py_col = numeric_cols[1]

        if cy_col is None:
            return None

        # Step 4: Find note column (usually between particulars and CY, has small integers or text like "3", "4")
        note_col = None
        for col_num in range(particulars_col + 1, cy_col):
            note_count = 0
            for row_num in range(header_row + 1, min(header_row + 20, ws.max_row + 1)):
                val = ws.cell(row=row_num, column=col_num).value
                if val is not None:
                    if isinstance(val, (int, float)) and 1 <= val <= 50:
                        note_count += 1
                    elif isinstance(val, str) and re.match(r'^\d{1,2}$', val.strip()):
                        note_count += 1
            if note_count >= 2:
                note_col = col_num
                break

        # Step 5: Find data start row (first row after header with text + number)
        data_start_row = header_row + 1
        for row_num in range(header_row + 1, min(header_row + 10, ws.max_row + 1)):
            desc = ws.cell(row=row_num, column=particulars_col).value
            cy_val = ws.cell(row=row_num, column=cy_col).value
            has_text = desc and isinstance(desc, str) and len(desc.strip()) > 1
            has_num = isinstance(cy_val, (int, float)) and not isinstance(cy_val, bool)
            if has_text and has_num:
                data_start_row = row_num
                break
            # Also accept rows that have text but might not have numbers yet (section headers above data)
            if has_text:
                data_start_row = row_num
                break

        return ColumnLayout(
            header_row=header_row,
            data_start_row=data_start_row,
            particulars_col=particulars_col,
            cy_col=cy_col,
            py_col=py_col if py_col else cy_col + 1,
            note_col=note_col,
        )


class AmountUnitDetector:
    """Detects amount scaling from text like "(Amount in '000)"."""

    UNIT_PATTERNS = [
        (r"in\s*['\u2018\u2019`]?\s*000|in\s*thousands", 1000),
        (r"in\s*['\u2018\u2019`]?\s*00|in\s*hundreds", 100),
        (r"in\s*lakhs?", 100000),
        (r"in\s*crores?", 10000000),
        (r"in\s*millions?", 1000000),
    ]

    def detect_multiplier(self, ws) -> float:
        """Scan first 10 rows for amount unit indication.

        CA-prepared files often have '(Amount in 000)' as a display label,
        but the underlying cell values (from formulas, read via data_only=True)
        are already in full rupees. We detect this by checking if numeric values
        have significant fractional parts (many decimal digits), which indicates
        the values are computed in full rupees rather than rounded thousands.
        """
        label_multiplier = 1.0
        for row_num in range(1, min(11, ws.max_row + 1)):
            for col_num in range(1, min(15, ws.max_column + 1)):
                val = ws.cell(row=row_num, column=col_num).value
                if val and isinstance(val, str):
                    val_lower = val.lower()
                    for pattern, multiplier in self.UNIT_PATTERNS:
                        if re.search(pattern, val_lower):
                            label_multiplier = float(multiplier)
                            break

        if label_multiplier == 1.0:
            return 1.0

        # Validate: check if cell values look like they already include the
        # multiplier (i.e. are in full rupees). If values have significant
        # fractional parts or are very large, the label is likely for display
        # only and the raw values are already absolute.
        decimal_count = 0
        integer_count = 0
        large_count = 0
        sample_count = 0

        for row_num in range(1, min(ws.max_row + 1, 60)):
            for col_num in range(1, min(20, ws.max_column + 1)):
                val = ws.cell(row=row_num, column=col_num).value
                if isinstance(val, bool) or val is None:
                    continue
                if isinstance(val, float):
                    sample_count += 1
                    # Check if it has significant decimal part
                    frac = abs(val - round(val))
                    if frac > 0.001:
                        decimal_count += 1
                    if abs(val) > 1_000_000:
                        large_count += 1
                elif isinstance(val, int):
                    sample_count += 1
                    if abs(val) > 1_000_000:
                        large_count += 1

        if sample_count == 0:
            return label_multiplier

        # If many values have decimals, the data is in full rupees (formula results).
        # The label is only for print display.
        decimal_ratio = decimal_count / sample_count
        if decimal_ratio > 0.1:
            return 1.0

        # If many values are already > 1M, applying another multiplier would be extreme
        large_ratio = large_count / sample_count
        if large_ratio > 0.15:
            return 1.0

        return label_multiplier


class SmartExcelParser:
    """Parser for real CA-prepared Indian financial statement Excel files."""

    def __init__(self, file_path: Union[str, Path]):
        self.file_path = Path(file_path)
        self.workbook = load_workbook(str(self.file_path), data_only=True)
        self.element_mapper = ElementMapper()
        self.sheet_detector = SheetDetector()
        self.report = ExtractionReport(format_detected="real_fs")

        # Classify sheets
        self.classifications = self.sheet_detector.classify_sheets(self.workbook)

    def parse_all(self) -> Dict[str, List[FinancialDataRow]]:
        """Parse all detected sheets. Returns same format as ExcelParser.parse_all()."""
        result = {}
        for cls in self.classifications:
            if cls.sheet_type == "unknown":
                continue
            try:
                rows = self._parse_sheet(cls)
                if rows:
                    result[cls.sheet_type] = rows
            except Exception as e:
                self.report.warnings.append(f"Error parsing {cls.sheet_name}: {e}")
        return result

    def _parse_sheet(self, cls: SheetClassification) -> List[FinancialDataRow]:
        """Parse a single sheet based on its type."""
        ws = self.workbook[cls.sheet_name]

        if cls.sheet_type == "fixed_assets":
            return self._parse_fixed_assets_sheet(ws)

        return self._parse_standard_sheet(ws, cls.sheet_type)

    def _parse_standard_sheet(self, ws, sheet_type: str) -> List[FinancialDataRow]:
        """Parse BS, PL, or CFS sheet."""
        # 1. Detect column layout
        col_detector = ColumnDetector()
        layout = col_detector.detect_layout(ws, sheet_type)
        if not layout:
            self.report.warnings.append(f"Could not detect column layout for {ws.title}")
            return []

        # 2. Detect amount multiplier
        unit_detector = AmountUnitDetector()
        multiplier = unit_detector.detect_multiplier(ws)
        self.report.amount_multiplier = multiplier

        # 3. Default period type based on sheet
        default_period = "instant" if sheet_type == "balance_sheet" else "duration"

        # 4. Extract rows
        rows = []
        current_section = None  # Track current BS section for subtotal inference
        bs_side = None  # Track "equity_liabilities" or "assets" side of BS
        # Sorted longest-first so "non-current assets" matches before "current assets"
        section_map = [
            ("shareholders' funds", "ShareholdersFunds"),
            ("shareholder funds", "ShareholdersFunds"),
            ("share holders funds", "ShareholdersFunds"),
            ("non-current liabilities", "NoncurrentLiabilities"),
            ("non current liabilities", "NoncurrentLiabilities"),
            ("non-current assets", "NoncurrentAssets"),
            ("non current assets", "NoncurrentAssets"),
            ("current liabilities", "CurrentLiabilities"),
            ("current assets", "CurrentAssets"),
        ]
        for row_num in range(layout.data_start_row, ws.max_row + 1):
            description = self._get_cell_text(ws, row_num, layout.particulars_col)
            # Also check adjacent columns (col+1 and col-1) for descriptions
            if not description:
                for alt_col in [layout.particulars_col + 1, layout.particulars_col - 1]:
                    if alt_col >= 1:
                        description = self._get_cell_text(ws, row_num, alt_col)
                        if description:
                            break
            # If still no description, check if this is a subtotal row (has values but no label)
            if not description:
                cy_val = self._get_numeric_value(ws, row_num, layout.cy_col, multiplier)
                py_val = self._get_numeric_value(ws, row_num, layout.py_col, multiplier)
                if (cy_val is not None or py_val is not None) and current_section:
                    # This is likely a subtotal for the current section
                    # Use exact element label to avoid wrong matching
                    subtotal_labels = {
                        "ShareholdersFunds": "Shareholders' funds",
                        "NoncurrentLiabilities": "Total Non-current liabilities",
                        "CurrentLiabilities": "Total Current liabilities",
                        "NoncurrentAssets": "Total Non-current assets",
                        "CurrentAssets": "Total Current assets",
                    }
                    section_lower = current_section.lower().strip()
                    for section_key, element_name in section_map:
                        if section_key in section_lower:
                            description = subtotal_labels.get(element_name, current_section)
                            break
                if not description:
                    continue

            # Clean description: strip numbering like "(a)", "(1)", "I.", roman numerals
            clean_desc = self._clean_description(description)
            if not clean_desc:
                continue

            # Track which side of Balance Sheet we're on
            desc_lower = clean_desc.lower().strip()
            if "equity and liabilities" in desc_lower or "equity & liabilities" in desc_lower:
                bs_side = "equity_liabilities"
            elif desc_lower == "assets" or desc_lower == "asset":
                bs_side = "assets"

            # Handle generic "TOTAL" rows in Balance Sheet — map based on BS side
            if desc_lower == "total" and sheet_type == "balance_sheet":
                if bs_side == "equity_liabilities":
                    clean_desc = "Total Equity and Liabilities"
                elif bs_side == "assets":
                    clean_desc = "Total Assets"

            # Always track section headers for subtotal inference
            # Only track if it's a section header, not a line item (skip "Other ..." items)
            desc_lower_check = clean_desc.lower().strip()
            if not desc_lower_check.startswith("other "):
                for section_key, _element in section_map:
                    if section_key in desc_lower_check:
                        current_section = clean_desc
                        break

            # Get values
            cy_val = self._get_numeric_value(ws, row_num, layout.cy_col, multiplier)
            py_val = self._get_numeric_value(ws, row_num, layout.py_col, multiplier)

            # Skip rows with no numeric values (section headers)
            if cy_val is None and py_val is None:
                continue

            # Skip known skip patterns
            if self._is_skip_row(clean_desc):
                continue

            # Map to XBRL element
            # For Cash Flow sheet: try CF-specific prefixed lookup first to avoid
            # mapping "Inventories" to BS element instead of CF adjustment element
            mapping = None
            if sheet_type == "cash_flow":
                # Try CF-specific patterns first (e.g. "movement in inventories")
                for cf_prefix in ["movement in ", "adjustment for ", "decrease/(increase) in ",
                                  "increase/(decrease) in ", "(increase)/decrease in "]:
                    mapping = self.element_mapper.map_element(cf_prefix + clean_desc)
                    if mapping and mapping.period_type == "duration":
                        break
                    mapping = None

            if not mapping:
                mapping = self.element_mapper.map_element(clean_desc)

            xbrl_element = ""
            period_type = default_period
            unit = "INR"

            if mapping:
                # Skip BS elements (instant period_type) when on CF/PL sheets
                # to prevent duplication (e.g. "Total Current assets" in CFS)
                if sheet_type != "balance_sheet" and mapping.period_type == "instant":
                    # This is a BS element appearing in a non-BS sheet — skip it
                    self.report.total_items_unmapped += 1
                    continue

                xbrl_element = f"{mapping.namespace}:{mapping.element}"
                # Only BS uses the mapping's period_type (instant for BS items).
                # P&L and CFS are always duration.
                if sheet_type == "balance_sheet":
                    period_type = mapping.period_type
                else:
                    period_type = "duration"
                unit = mapping.unit
                self.report.total_items_mapped += 1
            else:
                self.report.total_items_unmapped += 1
                self.report.unmapped_items.append({
                    "sheet": ws.title,
                    "row": row_num,
                    "description": clean_desc,
                    "cy_value": float(cy_val) if cy_val else None,
                    "py_value": float(py_val) if py_val else None,
                })

            self.report.total_items_extracted += 1

            # Handle EPS (unit should be INRPerShare, not INR)
            if mapping and mapping.element in ("BasicEarningPerEquityShare", "DilutedEarningsPerEquityShare"):
                unit = "INRPerShare"
                # EPS values should NOT be multiplied
                cy_val = self._get_numeric_value(ws, row_num, layout.cy_col, 1)
                py_val = self._get_numeric_value(ws, row_num, layout.py_col, 1)

            row = FinancialDataRow(
                xbrl_element=xbrl_element,
                description=clean_desc,
                cy_value=cy_val,
                py_value=py_val,
                period_type=period_type,
                unit=unit,
            )
            rows.append(row)

        return rows

    def _parse_fixed_assets_sheet(self, ws) -> List[FinancialDataRow]:
        """Parse fixed assets depreciation schedule."""
        rows = []

        # Detect multiplier for this sheet
        unit_detector = AmountUnitDetector()
        multiplier = unit_detector.detect_multiplier(ws)

        # Find header rows: look for "Net Block" or "Gross Block" in rows 5-15
        header_main_row = None
        header_sub_row = None
        net_block_start_col = None

        for row_num in range(1, min(20, ws.max_row + 1)):
            for col_num in range(1, min(20, ws.max_column + 1)):
                val = ws.cell(row=row_num, column=col_num).value
                if val and isinstance(val, str):
                    low = val.strip().lower()
                    if "net block" in low:
                        header_main_row = row_num
                        net_block_start_col = col_num
                    if "gross block" in low and header_main_row is None:
                        header_main_row = row_num

        if header_main_row is None:
            self.report.warnings.append(f"Could not find fixed assets header in {ws.title}")
            return rows

        # The sub-header row is typically header_main_row + 1
        header_sub_row = header_main_row + 1

        # Find the asset name column (usually col B or C) — look for "Particulars" or "Description"
        asset_col = None
        for col_num in range(1, min(10, ws.max_column + 1)):
            for check_row in [header_main_row, header_sub_row, header_main_row - 1]:
                if check_row < 1:
                    continue
                val = ws.cell(row=check_row, column=col_num).value
                if val and isinstance(val, str):
                    low = val.strip().lower()
                    if "particular" in low or "description" in low or "asset" in low:
                        asset_col = col_num
                        break
            if asset_col:
                break

        if asset_col is None:
            # Default: column after "Sl. No." (usually col C = 3)
            asset_col = 3

        # Find Net Block CY and PY columns
        # Net Block typically has sub-headers for current and previous year dates
        net_cy_col = None
        net_py_col = None
        dep_for_year_col = None

        if net_block_start_col:
            # Check sub-header row for year indicators under Net Block
            for col_num in range(net_block_start_col, min(net_block_start_col + 5, ws.max_column + 1)):
                val = ws.cell(row=header_sub_row, column=col_num).value
                if val and isinstance(val, str):
                    years = re.findall(r'20\d{2}', val)
                    if years:
                        max_year = max(int(y) for y in years)
                        if net_cy_col is None:
                            net_cy_col = col_num
                        elif max_year < int(re.findall(r'20\d{2}', str(ws.cell(row=header_sub_row, column=net_cy_col).value))[0]):
                            net_py_col = col_num
                        else:
                            net_py_col = net_cy_col
                            net_cy_col = col_num

        # Also try to find "Depreciation for the year" column
        # Look in the depreciation block area for a column with year-amounts
        for col_num in range(1, min(20, ws.max_column + 1)):
            val = ws.cell(row=header_sub_row, column=col_num).value
            if val and isinstance(val, str):
                low = val.strip().lower()
                if any(kw in low for kw in ["for the year", "for the period", "addition", "charge"]):
                    # Check if this is in the depreciation section
                    main_val = ws.cell(row=header_main_row, column=col_num).value
                    # It could be under the merged "DEPRECIATION BLOCK" header
                    # Also check nearby main-row cells
                    if main_val and isinstance(main_val, str) and "depreci" in main_val.lower():
                        dep_for_year_col = col_num
                    elif not main_val:
                        # Merged cell - check leftward for "DEPRECIATION"
                        for check_col in range(max(1, col_num - 5), col_num):
                            cv = ws.cell(row=header_main_row, column=check_col).value
                            if cv and isinstance(cv, str) and "depreci" in cv.lower():
                                dep_for_year_col = col_num
                                break

        # Fallback: try to find net block columns by looking at last numeric columns
        if net_cy_col is None:
            # Scan sub-header for year patterns
            year_cols = []
            for col_num in range(asset_col + 1, min(20, ws.max_column + 1)):
                val = ws.cell(row=header_sub_row, column=col_num).value
                if val and isinstance(val, str):
                    years = re.findall(r'20\d{2}', val)
                    if years:
                        max_year = max(int(y) for y in years)
                        year_cols.append((col_num, max_year))

            # The last two year-columns are typically Net Block CY and PY
            if len(year_cols) >= 2:
                year_cols.sort(key=lambda x: x[0])  # sort by column position
                net_py_col = year_cols[-1][0]  # last column
                net_cy_col = year_cols[-2][0]  # second-to-last
                # But CY should have the higher year
                if year_cols[-1][1] > year_cols[-2][1]:
                    net_cy_col = year_cols[-1][0]
                    net_py_col = year_cols[-2][0]

        # Data starts after sub-header
        data_start = header_sub_row + 1

        # Extract asset rows
        total_dep_cy = Decimal("0")
        total_dep_py = Decimal("0")
        total_net_cy = Decimal("0")
        total_net_py = Decimal("0")
        found_total = False

        for row_num in range(data_start, min(data_start + 30, ws.max_row + 1)):
            asset_name = self._get_cell_text(ws, row_num, asset_col)
            if not asset_name:
                continue

            low = asset_name.strip().lower()
            # Check if this is a "Total" row
            is_total = "total" in low

            if is_total:
                found_total = True
                # Get total depreciation for year if we found the column
                if dep_for_year_col:
                    dep_val = self._get_numeric_value(ws, row_num, dep_for_year_col, multiplier)
                    if dep_val is not None:
                        total_dep_cy = dep_val

                # Get total net block
                if net_cy_col:
                    nb_val = self._get_numeric_value(ws, row_num, net_cy_col, multiplier)
                    if nb_val is not None:
                        total_net_cy = nb_val
                if net_py_col:
                    nb_val = self._get_numeric_value(ws, row_num, net_py_col, multiplier)
                    if nb_val is not None:
                        total_net_py = nb_val
                break

        # If we didn't find a total row, sum individual rows
        if not found_total:
            for row_num in range(data_start, min(data_start + 30, ws.max_row + 1)):
                asset_name = self._get_cell_text(ws, row_num, asset_col)
                if not asset_name or len(asset_name.strip()) < 2:
                    continue
                if self._is_skip_row(asset_name):
                    continue

                if net_cy_col:
                    val = self._get_numeric_value(ws, row_num, net_cy_col, multiplier)
                    if val is not None:
                        total_net_cy += val
                if net_py_col:
                    val = self._get_numeric_value(ws, row_num, net_py_col, multiplier)
                    if val is not None:
                        total_net_py += val
                if dep_for_year_col:
                    val = self._get_numeric_value(ws, row_num, dep_for_year_col, multiplier)
                    if val is not None:
                        total_dep_cy += val

        # Create FinancialDataRow objects for total depreciation and net block
        if total_dep_cy or total_dep_py:
            dep_mapping = self.element_mapper.map_element("depreciation")
            rows.append(FinancialDataRow(
                xbrl_element=f"{dep_mapping.namespace}:{dep_mapping.element}" if dep_mapping else "",
                description="Depreciation for the year",
                cy_value=total_dep_cy if total_dep_cy else None,
                py_value=total_dep_py if total_dep_py else None,
                period_type="duration",
                unit="INR",
            ))
            if dep_mapping:
                self.report.total_items_mapped += 1
            else:
                self.report.total_items_unmapped += 1
            self.report.total_items_extracted += 1

        if total_net_cy or total_net_py:
            asset_mapping = self.element_mapper.map_element("tangible assets")
            rows.append(FinancialDataRow(
                xbrl_element=f"{asset_mapping.namespace}:{asset_mapping.element}" if asset_mapping else "",
                description="Tangible Assets (Net Block)",
                cy_value=total_net_cy if total_net_cy else None,
                py_value=total_net_py if total_net_py else None,
                period_type="instant",
                unit="INR",
            ))
            if asset_mapping:
                self.report.total_items_mapped += 1
            else:
                self.report.total_items_unmapped += 1
            self.report.total_items_extracted += 1

        return rows

    def _get_cell_text(self, ws, row, col) -> str:
        """Get text value from cell, handling None."""
        val = ws.cell(row=row, column=col).value
        if val is None:
            return ""
        return str(val).strip()

    def _get_numeric_value(self, ws, row, col, multiplier) -> Optional[Decimal]:
        """Get numeric value from cell, applying multiplier."""
        val = ws.cell(row=row, column=col).value
        if val is None:
            return None
        if isinstance(val, bool):
            return None
        if isinstance(val, (int, float)):
            try:
                return Decimal(str(val)) * Decimal(str(multiplier))
            except (InvalidOperation, ValueError):
                return None
        # Try parsing string
        if isinstance(val, str):
            clean = val.replace(",", "").replace("(", "-").replace(")", "").strip()
            if not clean or clean == "-":
                return None
            try:
                return Decimal(clean) * Decimal(str(multiplier))
            except (InvalidOperation, ValueError):
                return None
        return None

    def _clean_description(self, text: str) -> str:
        """Remove numbering prefixes like (a), (1), I., II., etc."""
        if not text:
            return ""
        # Remove leading patterns like "(a)", "(b)", "(1)", "(i)", "(ii)"
        cleaned = re.sub(r'^\s*\([a-z0-9]+\)\s*', '', text)
        # Remove leading Roman numerals like "I.", "II.", "III.", etc.
        cleaned = re.sub(r'^\s*[IVXLC]+\.\s*', '', cleaned)
        # Remove leading numbers like "1.", "2.", "3."
        cleaned = re.sub(r'^\s*\d+\.\s*', '', cleaned)
        # Remove leading "(1)", "(2)" with numbers
        cleaned = re.sub(r'^\s*\(\d+\)\s*', '', cleaned)
        return cleaned.strip()

    def _is_skip_row(self, description: str) -> bool:
        """Check if row should be skipped."""
        lower = description.lower()
        skip_patterns = [
            "as per our report",
            "for and on behalf",
            "chartered accountant",
            "director",
            "company secretary",
            "balance sheet as at",
            "statement of profit",
            "cash flow statement",
            "cin:",
            "amount in",
            "particulars",
            "note no",
            "notes",
        ]
        if len(lower) < 3:
            return True
        for pattern in skip_patterns:
            if lower == pattern or (lower.startswith(pattern) and len(lower) < len(pattern) + 5):
                return True
        return False

    def get_available_sheets(self) -> List[str]:
        """Get list of detected sheet types."""
        return [c.sheet_type for c in self.classifications if c.sheet_type != "unknown"]

    def get_extraction_report(self) -> Dict:
        """Get extraction diagnostics."""
        return {
            "format": self.report.format_detected,
            "sheets": [{"name": c.sheet_name, "type": c.sheet_type, "confidence": c.confidence} for c in self.classifications],
            "total_extracted": self.report.total_items_extracted,
            "total_mapped": self.report.total_items_mapped,
            "total_unmapped": self.report.total_items_unmapped,
            "unmapped_items": self.report.unmapped_items[:20],
            "warnings": self.report.warnings,
            "amount_multiplier": self.report.amount_multiplier,
        }

    def close(self):
        if self.workbook:
            self.workbook.close()

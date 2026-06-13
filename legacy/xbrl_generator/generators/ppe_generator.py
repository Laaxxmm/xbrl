"""
PPE (Property Plant & Equipment) Movement Schedule Generator

Generates the PPE movement table facts with dimensional contexts for:
- Main totals (PPE_Main)
- Per asset class (PPE_1, PPE_PlantAndEquipmentMember_1, etc.)

Each has Gross Block, Depreciation (Accumulated), and Net Block (Carrying) sub-contexts.
"""

from typing import List, Dict, Optional, Tuple
from ..models.fact import XBRLFact
from ..models.company import CompanyConfig
import openpyxl


def _monetary(element: str, context: str, value) -> XBRLFact:
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref="INR", decimals="0")


def _text(element: str, context: str, value: str) -> XBRLFact:
    return XBRLFact(element=element, context_ref=context, value=value,
                    unit_ref=None, decimals=None)


class PPERow:
    """Represents one asset class row in the PPE schedule."""
    def __init__(self, name: str, index: int):
        self.name = name
        self.index = index
        self.gross_opening: float = 0
        self.gross_additions: float = 0
        self.gross_deletions: float = 0
        self.gross_closing: float = 0
        self.dep_opening: float = 0
        self.dep_for_year: float = 0
        self.dep_adjustments: float = 0
        self.dep_closing: float = 0
        self.net_cy: float = 0
        self.net_py: float = 0


class PPEGenerator:
    """Parse Fixed Assets sheet and generate PPE dimensional facts."""

    def __init__(self, company: CompanyConfig):
        self.company = company
        self.facts: List[XBRLFact] = []
        self.asset_rows: List[PPERow] = []
        self.total_row: Optional[PPERow] = None

    def parse_fixed_assets_sheet(self, excel_path: str) -> bool:
        """Parse the Dep Comp Act sheet to extract PPE data."""
        try:
            wb = openpyxl.load_workbook(excel_path, data_only=True)
        except Exception:
            return False

        # Find the depreciation schedule sheet
        target_ws = None
        for ws in wb.worksheets:
            title = ws.title.lower()
            if 'dep comp' in title or 'dep_comp' in title:
                target_ws = ws
                break

        if not target_ws:
            for ws in wb.worksheets:
                title = ws.title.lower()
                if 'dep' in title and 'it' not in title:
                    target_ws = ws
                    break

        if not target_ws:
            return False

        ws = target_ws

        # Find header row (contains "Gross Block" or "Particulars" + "Additions")
        header_row = None
        for row in range(1, min(15, ws.max_row + 1)):
            row_text = " ".join(str(ws.cell(row, c).value or "").lower() for c in range(1, 15))
            if "particulars" in row_text and ("gross" in row_text or "additions" in row_text):
                header_row = row
                break

        if not header_row:
            return False

        # Find column positions by scanning header rows
        # Typical: Sl.No | Particulars | Gross Opening | Additions | Deletions | Gross Closing |
        #          Dep Opening | Dep for year | Adjustments | Dep Closing | Net CY | Net PY
        cols = self._detect_columns(ws, header_row)
        if not cols:
            return False

        # Parse data rows
        data_start = header_row + 1
        # Skip any sub-header rows (like "Rs." row)
        for row in range(data_start, data_start + 5):
            val = str(ws.cell(row, cols['particulars']).value or "").strip().lower()
            if val in ['rs.', 'rs', '', 'amount']:
                data_start = row + 1
            else:
                break

        # Parse asset rows
        index = 1
        for row in range(data_start, ws.max_row + 1):
            desc = str(ws.cell(row, cols['particulars']).value or "").strip()
            if not desc:
                continue

            # Check if total row
            is_total = 'total' in desc.lower()

            ppe_row = PPERow(desc, index if not is_total else 0)
            ppe_row.gross_opening = self._num(ws, row, cols.get('gross_opening'))
            ppe_row.gross_additions = self._num(ws, row, cols.get('gross_additions'))
            ppe_row.gross_deletions = self._num(ws, row, cols.get('gross_deletions'))
            ppe_row.gross_closing = self._num(ws, row, cols.get('gross_closing'))
            ppe_row.dep_opening = self._num(ws, row, cols.get('dep_opening'))
            ppe_row.dep_for_year = self._num(ws, row, cols.get('dep_for_year'))
            ppe_row.dep_adjustments = self._num(ws, row, cols.get('dep_adjustments'))
            ppe_row.dep_closing = self._num(ws, row, cols.get('dep_closing'))
            ppe_row.net_cy = self._num(ws, row, cols.get('net_cy'))
            ppe_row.net_py = self._num(ws, row, cols.get('net_py'))

            if is_total:
                self.total_row = ppe_row
            else:
                self.asset_rows.append(ppe_row)
                index += 1

        wb.close()
        return len(self.asset_rows) > 0

    def _detect_columns(self, ws, header_row) -> Optional[Dict[str, int]]:
        """Detect column positions from header row."""
        cols = {}

        # Scan across columns
        for col in range(1, 20):
            val = str(ws.cell(header_row, col).value or "").strip().lower()
            # Also check row below for sub-headers
            val2 = str(ws.cell(header_row + 1, col).value or "").strip().lower()
            combined = val + " " + val2

            if 'particular' in val:
                cols['particulars'] = col
            elif 'balance' in combined and 'as on 01' in combined or 'as at 1' in combined:
                cols['gross_opening'] = col
            elif 'addition' in combined:
                cols['gross_additions'] = col
            elif 'deletion' in combined or 'disposal' in combined:
                cols['gross_deletions'] = col

        if 'particulars' not in cols:
            # Try column 2 as default for particulars
            cols['particulars'] = 2

        # If we didn't find explicit columns, use positional layout
        # Standard layout: Particulars(2) | GrossOpening(3) | Additions(4) | Deletions(5) | GrossClosing(6) |
        #                  DepOpening(7) | DepForYear(8) | DepAdj(9) | DepClosing(10) | NetCY(11) | NetPY(12)
        if 'gross_opening' not in cols:
            p = cols.get('particulars', 2)
            cols['gross_opening'] = p + 1
            cols['gross_additions'] = p + 2
            cols['gross_deletions'] = p + 3
            cols['gross_closing'] = p + 4
            cols['dep_opening'] = p + 5
            cols['dep_for_year'] = p + 6
            cols['dep_adjustments'] = p + 7
            cols['dep_closing'] = p + 8
            cols['net_cy'] = p + 9
            cols['net_py'] = p + 10
        else:
            # Fill remaining from positional offset
            go = cols['gross_opening']
            cols.setdefault('gross_additions', go + 1)
            cols.setdefault('gross_deletions', go + 2)
            cols.setdefault('gross_closing', go + 3)
            cols.setdefault('dep_opening', go + 4)
            cols.setdefault('dep_for_year', go + 5)
            cols.setdefault('dep_adjustments', go + 6)
            cols.setdefault('dep_closing', go + 7)
            cols.setdefault('net_cy', go + 8)
            cols.setdefault('net_py', go + 9)

        return cols

    def _num(self, ws, row, col) -> float:
        """Get numeric value from cell."""
        if col is None:
            return 0.0
        val = ws.cell(row, col).value
        if val is None:
            return 0.0
        try:
            return float(val)
        except (ValueError, TypeError):
            return 0.0

    def generate_facts(self) -> List[XBRLFact]:
        """Generate PPE dimensional facts."""
        self.facts = []

        # Generate Main (total) row
        total = self.total_row or self._compute_total()
        if total:
            self._generate_row_facts("PPE_Main", total)

        # Generate per-asset rows
        for asset in self.asset_rows:
            prefix = f"PPE_{asset.index}"
            self._generate_row_facts(prefix, asset)

            # Also generate PlantAndEquipmentMember variant
            member_prefix = f"PPE_PlantAndEquipmentMember_{asset.index}"
            self._generate_row_facts(member_prefix, asset)

        return self.facts

    def _compute_total(self) -> Optional[PPERow]:
        """Compute total row from individual assets."""
        if not self.asset_rows:
            return None
        total = PPERow("Total", 0)
        for a in self.asset_rows:
            total.gross_opening += a.gross_opening
            total.gross_additions += a.gross_additions
            total.gross_deletions += a.gross_deletions
            total.gross_closing += a.gross_closing
            total.dep_opening += a.dep_opening
            total.dep_for_year += a.dep_for_year
            total.dep_adjustments += a.dep_adjustments
            total.dep_closing += a.dep_closing
            total.net_cy += a.net_cy
            total.net_py += a.net_py
        return total

    def _generate_row_facts(self, prefix: str, row: PPERow):
        """Generate facts for one PPE row (asset class or total)."""
        # Context naming: {prefix}_{period}_{923}_{2680}_{year}_{block}
        # 923 = PPE table code, 2680 = sub-table code

        for year in ["CY", "PY"]:
            # Gross Block contexts
            d_gross = f"{prefix}_D_{year}_923_2680_{year}_Gross"
            i_gross = f"{prefix}_I_{year}_923_2680_{year}_Gross"

            # Accumulated Depreciation contexts
            d_accum = f"{prefix}_D_{year}_923_2680_{year}_Accumulated"
            i_accum = f"{prefix}_I_{year}_923_2680_{year}_Accumulated"

            if year == "CY":
                # Gross Block - Duration (additions/deletions during CY)
                self.facts.append(_monetary("in-gaap:AdditionsOtherThanThroughBusinessCombinationsTangibleAssets", d_gross, row.gross_additions))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssets", d_gross, row.gross_deletions))
                self.facts.append(_monetary("in-gaap:AcquisitionsThroughBusinessCombinationsTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:RevaluationIncreaseDecreaseTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsOthers", d_gross, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsThroughDemergers", d_gross, 0))
                self.facts.append(_monetary("in-gaap:IncreaseDecreaseThroughNetExchangeDifferencesTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssetsOthers", d_gross, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssets", d_gross, 0))
                # ChangesInTangibleAssets on Gross = gross_closing - gross_opening
                self.facts.append(_monetary("in-gaap:ChangesInTangibleAssets", d_gross, row.gross_closing - row.gross_opening))

                # Gross Block - Instant (closing balance CY)
                self.facts.append(_monetary("in-gaap:TangibleAssets", i_gross, row.gross_closing))

                # Depreciation - Duration (for CY)
                self.facts.append(_monetary("in-gaap:DepreciationTangibleAssets", d_accum, row.dep_for_year))
                self.facts.append(_monetary("in-gaap:ImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_accum, 0))
                self.facts.append(_monetary("in-gaap:ReversalOfImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_accum, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssets", d_accum, row.dep_adjustments))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsOthers", d_accum, 0))
                # ChangesInTangibleAssets on Accumulated = dep_closing - dep_opening
                self.facts.append(_monetary("in-gaap:ChangesInTangibleAssets", d_accum, row.dep_closing - row.dep_opening))

                # Depreciation - Instant (closing accumulated dep)
                self.facts.append(_monetary("in-gaap:TangibleAssets", i_accum, row.dep_closing))

            else:  # PY
                # For PY, we have opening/closing balances + zero movements
                self.facts.append(_monetary("in-gaap:TangibleAssets", i_gross, row.gross_opening))
                self.facts.append(_monetary("in-gaap:TangibleAssets", i_accum, row.dep_opening))

                # PY duration - Gross Block
                self.facts.append(_monetary("in-gaap:AdditionsOtherThanThroughBusinessCombinationsTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:AcquisitionsThroughBusinessCombinationsTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:RevaluationIncreaseDecreaseTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsOthers", d_gross, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsThroughDemergers", d_gross, 0))
                self.facts.append(_monetary("in-gaap:IncreaseDecreaseThroughNetExchangeDifferencesTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssetsOthers", d_gross, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssets", d_gross, 0))
                self.facts.append(_monetary("in-gaap:ChangesInTangibleAssets", d_gross, 0))

                # PY duration - Accumulated
                self.facts.append(_monetary("in-gaap:DepreciationTangibleAssets", d_accum, 0))
                self.facts.append(_monetary("in-gaap:ImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_accum, 0))
                self.facts.append(_monetary("in-gaap:ReversalOfImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_accum, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssets", d_accum, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsOthers", d_accum, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsThroughDemergers", d_accum, 0))
                self.facts.append(_monetary("in-gaap:ChangesInTangibleAssets", d_accum, 0))

        # PPY Gross (opening balance of PY = PPY closing)
        i_ppy_gross = f"{prefix}_I_PPY_923_2680_PPY_Gross"
        i_ppy_accum = f"{prefix}_I_PPY_923_2680_PPY_Accumulated"
        self.facts.append(_monetary("in-gaap:TangibleAssets", i_ppy_gross, row.gross_opening))
        self.facts.append(_monetary("in-gaap:TangibleAssets", i_ppy_accum, row.dep_opening))

        # Net Block (Carrying value) contexts
        for year in ["CY", "PY"]:
            d_carry = f"{prefix}_D_{year}_923_2680_{year}_Carrying"
            i_carry = f"{prefix}_I_{year}_923_2680_{year}_Carrying"

            if year == "CY":
                self.facts.append(_monetary("in-gaap:TangibleAssets", i_carry, row.net_cy))
                self.facts.append(_monetary("in-gaap:ChangesInTangibleAssets", d_carry, row.net_cy - row.net_py))
                # Carrying block duration facts - all movement elements + text facts
                self.facts.append(_monetary("in-gaap:AdditionsOtherThanThroughBusinessCombinationsTangibleAssets", d_carry, row.gross_additions))
                self.facts.append(_monetary("in-gaap:AcquisitionsThroughBusinessCombinationsTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssets", d_carry, row.gross_deletions))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsOthers", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsThroughDemergers", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DepreciationTangibleAssets", d_carry, row.dep_for_year))
                self.facts.append(_monetary("in-gaap:ImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:ReversalOfImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:RevaluationIncreaseDecreaseTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:IncreaseDecreaseThroughNetExchangeDifferencesTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssetsOthers", d_carry, 0))
                self.facts.append(_text("in-gaap:DepreciationMethodTangibleAssets", d_carry, "SLM"))
                self.facts.append(_text("in-gaap:UsefulLivesOrDepreciationRatesTangibleAssets", d_carry, "As per Schedule II"))
            else:
                self.facts.append(_monetary("in-gaap:TangibleAssets", i_carry, row.net_py))
                self.facts.append(_monetary("in-gaap:ChangesInTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:AdditionsOtherThanThroughBusinessCombinationsTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:AcquisitionsThroughBusinessCombinationsTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsOthers", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DisposalsTangibleAssetsThroughDemergers", d_carry, 0))
                self.facts.append(_monetary("in-gaap:DepreciationTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:ImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:ReversalOfImpairmentLossRecognisedInProfitOrLossTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:RevaluationIncreaseDecreaseTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:IncreaseDecreaseThroughNetExchangeDifferencesTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssets", d_carry, 0))
                self.facts.append(_monetary("in-gaap:OtherAdjustmentsTangibleAssetsOthers", d_carry, 0))
                self.facts.append(_text("in-gaap:DepreciationMethodTangibleAssets", d_carry, "SLM"))
                self.facts.append(_text("in-gaap:UsefulLivesOrDepreciationRatesTangibleAssets", d_carry, "As per Schedule II"))

        # PPY carrying
        i_ppy_carry = f"{prefix}_I_PPY_923_2680_PPY_Carrying"
        self.facts.append(_monetary("in-gaap:TangibleAssets", i_ppy_carry, row.net_py))

    def get_context_ids(self) -> List[str]:
        """Return all dimensional context IDs generated."""
        return list(set(f.context_ref for f in self.facts))

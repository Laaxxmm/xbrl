"""
Context Generator

Generates all required XBRL contexts for an instance document.
Handles base contexts and dimensional contexts.
"""

from typing import List, Dict, Optional
from datetime import date

from ..models.company import CompanyConfig
from ..models.context import (
    XBRLContext, PeriodType, DimensionMember,
    create_base_contexts, create_dimensional_context, create_typed_dimension_context
)
from ..mappers.dimension_mapper import DimensionMapper


class ContextGenerator:
    """
    Generates all XBRL contexts needed for a filing.
    
    Creates:
    - Base contexts (D_CY, I_CY, D_PY, I_PY, I_PPY)
    - Dimensional contexts for share capital, borrowings, PPE, etc.
    - Typed dimension contexts for directors, auditors, related parties
    """
    
    def __init__(self, company_config: CompanyConfig, dimension_mapper: DimensionMapper = None):
        self.company = company_config
        self.dimension_mapper = dimension_mapper or DimensionMapper()
        self.contexts: Dict[str, XBRLContext] = {}
    
    def generate_all(self) -> List[XBRLContext]:
        """
        Generate all required contexts.
        
        Returns:
            List of all XBRLContext objects
        """
        self._generate_base_contexts()
        self._generate_share_capital_contexts()
        self._generate_shareholder_contexts()
        self._generate_reserves_contexts()
        self._generate_borrowing_contexts()
        self._generate_ppe_contexts()
        self._generate_inventory_contexts()
        self._generate_director_contexts()
        self._generate_auditor_contexts()
        self._generate_signing_director_contexts()
        self._generate_related_party_contexts()
        self._generate_shareholding_pattern_contexts()
        
        return list(self.contexts.values())
    
    def _add_context(self, context: XBRLContext):
        """Add a context to the collection."""
        self.contexts[context.id] = context
    
    def _generate_base_contexts(self):
        """Generate the 5 base contexts."""
        period = self.company.reporting_period
        
        base_contexts = create_base_contexts(
            cin=self.company.cin,
            cy_start=period.cy_start,
            cy_end=period.cy_end,
            py_start=period.py_start,
            py_end=period.py_end,
            ppy_end=period.ppy_end
        )
        
        for ctx in base_contexts:
            self._add_context(ctx)
    
    def get_base_context(self, period: str) -> Optional[XBRLContext]:
        """Get a base context by period code."""
        return self.contexts.get(period)
    
    def _generate_share_capital_contexts(self):
        """Generate contexts for share capital dimensions."""
        # Get dimension members for equity shares
        equity_dims = self.dimension_mapper.create_dimension_members(
            "share_capital",
            {"share_type": "equity"}
        )
        
        # Create dimensional contexts for each base context
        for base_id in ["D_CY", "I_CY", "D_PY", "I_PY", "I_PPY"]:
            base = self.contexts.get(base_id)
            if base:
                # Equity shares context
                dim_ctx = create_dimensional_context(
                    base, equity_dims, "EquitySharesMember"
                )
                self._add_context(dim_ctx)
        
        # Preference shares if applicable
        if self.company.share_capital.preference_shares:
            pref_dims = self.dimension_mapper.create_dimension_members(
                "share_capital",
                {"share_type": "preference"}
            )
            for base_id in ["D_CY", "I_CY", "D_PY", "I_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    dim_ctx = create_dimensional_context(
                        base, pref_dims, "PreferenceSharesMember"
                    )
                    self._add_context(dim_ctx)
    
    def _generate_shareholder_contexts(self):
        """Generate contexts for shareholder-wise breakup."""
        for i, shareholder in enumerate(self.company.shareholders, 1):
            # Combine equity axis with typed shareholder axis
            equity_dims = self.dimension_mapper.create_dimension_members(
                "share_capital",
                {"share_type": "equity"}
            )
            
            # Add typed dimension for shareholder
            shareholder_dim = DimensionMember(
                axis="in-gaap:NameOfShareholderAxis",
                is_typed=True,
                typed_domain="in-gaap:NameOfShareholderDomain",
                typed_value=str(i)
            )
            
            all_dims = equity_dims + [shareholder_dim]
            
            for base_id in ["D_CY", "D_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    dim_ctx = create_dimensional_context(
                        base, all_dims, f"Shareholder{i}Member"
                    )
                    self._add_context(dim_ctx)
    
    def _generate_reserves_contexts(self):
        """Generate contexts for reserves breakdown."""
        reserve_types = ["surplus", "capital_reserve", "securities_premium", "general_reserve"]
        
        for reserve_type in reserve_types:
            config = self.dimension_mapper.get_configuration("reserves")
            if not config or not config.axes:
                continue
            
            axis = config.axes[0]
            if reserve_type not in axis.members:
                continue
            
            dims = [DimensionMember(
                axis=axis.axis,
                member=axis.members[reserve_type]
            )]
            
            for base_id in ["D_CY", "I_CY", "D_PY", "I_PY", "I_PPY"]:
                base = self.contexts.get(base_id)
                if base:
                    dim_ctx = create_dimensional_context(
                        base, dims, f"{reserve_type.title()}Member"
                    )
                    self._add_context(dim_ctx)
    
    def _generate_borrowing_contexts(self):
        """Generate contexts for borrowings breakdown."""
        # Common borrowing combinations
        borrowing_combos = [
            ("long_term", "from_directors", "unsecured"),
            ("long_term", "from_related_parties", "unsecured"),
            ("long_term", "term_loans", "secured"),
            ("short_term", "from_banks", "secured"),
            ("short_term", "from_banks", "unsecured"),
            ("short_term", "from_directors", "unsecured"),
        ]
        
        for i, (time_period, borrowing_type, security) in enumerate(borrowing_combos, 1):
            dims = self.dimension_mapper.get_borrowing_dimensions(
                time_period, borrowing_type, security
            )
            
            if dims:
                for base_id in ["I_CY", "I_PY"]:
                    base = self.contexts.get(base_id)
                    if base:
                        suffix = f"Borrowing_{i}"
                        dim_ctx = create_dimensional_context(base, dims, suffix)
                        self._add_context(dim_ctx)
    
    def _generate_ppe_contexts(self):
        """Generate contexts for PPE/Fixed Assets schedule."""
        asset_classes = [
            "land", "buildings", "plant_equipment", "furniture",
            "vehicles", "office_equipment", "computers"
        ]
        
        value_types = [
            ("gross", "GrossCarrying"),
            ("accumulated", "AccumulatedDep"),
        ]
        
        for asset_class in asset_classes:
            for value_type, value_suffix in value_types:
                dims = self.dimension_mapper.get_ppe_dimensions(
                    asset_class=asset_class,
                    ownership="owned",
                    value_type=value_type
                )
                
                if dims:
                    for base_id in ["D_CY", "I_CY", "D_PY", "I_PY", "I_PPY"]:
                        base = self.contexts.get(base_id)
                        if base:
                            suffix = f"PPE_{asset_class}_{value_suffix}"
                            dim_ctx = create_dimensional_context(base, dims, suffix)
                            self._add_context(dim_ctx)
    
    def _generate_inventory_contexts(self):
        """Generate contexts for inventory breakdown."""
        inventory_types = ["raw_materials", "work_in_progress", "finished_goods", "stock_in_trade"]
        
        config = self.dimension_mapper.get_configuration("inventories")
        if not config or not config.axes:
            return
        
        axis = config.axes[0]
        
        for inv_type in inventory_types:
            if inv_type not in axis.members:
                continue
            
            dims = [DimensionMember(
                axis=axis.axis,
                member=axis.members[inv_type]
            )]
            
            for base_id in ["D_CY", "I_CY", "D_PY", "I_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = f"Inventory_{inv_type}"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
    
    def _generate_director_contexts(self):
        """Generate typed dimension contexts for directors."""
        for i, director in enumerate(self.company.directors, 1):
            dims = self.dimension_mapper.get_typed_dimension("directors", i)
            
            for base_id in ["D_CY", "D_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = f"Director_{i}"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
    
    def _generate_auditor_contexts(self):
        """Generate typed dimension contexts for auditors."""
        if self.company.auditor:
            dims = self.dimension_mapper.get_typed_dimension("auditors", 1)
            
            for base_id in ["D_CY", "D_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = "Auditor_1"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
    
    def _generate_signing_director_contexts(self):
        """Generate contexts for directors signing financial statements."""
        signing_directors = self.company.get_signing_directors()
        
        for i, director in enumerate(signing_directors, 1):
            # Financial statements signing
            dims = self.dimension_mapper.get_typed_dimension("signing_directors_fs", i)
            
            for base_id in ["D_CY", "D_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = f"SigningDirectorFS_{i}"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
        
        # Board report signing
        br_signers = self.company.get_board_report_signers()
        for i, director in enumerate(br_signers, 1):
            dims = self.dimension_mapper.get_typed_dimension("signing_directors_br", i)
            
            for base_id in ["D_CY", "D_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = f"SigningDirectorBR_{i}"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
    
    def _generate_related_party_contexts(self):
        """Generate typed dimension contexts for related parties."""
        for i, rp in enumerate(self.company.related_parties, 1):
            dims = self.dimension_mapper.get_typed_dimension("related_parties", i)
            
            for base_id in ["D_CY", "D_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = f"RelatedParty_{i}"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
    
    def _generate_shareholding_pattern_contexts(self):
        """Generate contexts for shareholding pattern."""
        pattern_categories = [
            "promoters", "indian", "individual_huf", "bodies_corporate",
            "public", "institutions", "non_institutions"
        ]
        
        config = self.dimension_mapper.get_configuration("shareholding_pattern")
        if not config or not config.axes:
            return
        
        axis = config.axes[0]
        
        for category in pattern_categories:
            if category not in axis.members:
                continue
            
            dims = [DimensionMember(
                axis=axis.axis,
                member=axis.members[category]
            )]
            
            for base_id in ["D_CY", "I_CY", "D_PY", "I_PY"]:
                base = self.contexts.get(base_id)
                if base:
                    suffix = f"ShareholdingPattern_{category}"
                    dim_ctx = create_dimensional_context(base, dims, suffix)
                    self._add_context(dim_ctx)
    
    def get_context(self, context_id: str) -> Optional[XBRLContext]:
        """Get a context by ID."""
        return self.contexts.get(context_id)
    
    def get_contexts_by_period(self, period: str) -> List[XBRLContext]:
        """Get all contexts for a given period (CY, PY, PPY)."""
        return [
            ctx for ctx in self.contexts.values()
            if period in ctx.id
        ]
    
    def get_dimensional_contexts(self) -> List[XBRLContext]:
        """Get all dimensional contexts."""
        return [ctx for ctx in self.contexts.values() if ctx.is_dimensional()]
    
    def get_context_count(self) -> int:
        """Get total number of contexts."""
        return len(self.contexts)

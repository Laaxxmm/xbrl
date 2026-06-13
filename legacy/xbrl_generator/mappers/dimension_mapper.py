"""
Dimension Mapper

Handles mapping of dimensional information for XBRL contexts.
Supports explicit and typed dimensions for various disclosure categories.
"""

import json
from pathlib import Path
from typing import Dict, List, Optional, Union
from dataclasses import dataclass, field

from ..models.context import DimensionMember


@dataclass
class DimensionAxis:
    """Represents a dimension axis with its members."""
    axis: str
    members: Dict[str, str] = field(default_factory=dict)
    is_typed: bool = False
    typed_domain: Optional[str] = None


@dataclass
class DimensionConfiguration:
    """Configuration for a dimensional disclosure category."""
    name: str
    axes: List[DimensionAxis] = field(default_factory=list)
    context_id_pattern: str = ""


class DimensionMapper:
    """
    Maps disclosure categories to dimensional contexts.
    
    Handles:
    - Share capital dimensions
    - Borrowings dimensions (3-axis)
    - Fixed assets dimensions (3-axis)
    - Inventory dimensions
    - Related party typed dimensions
    - Director/Auditor typed dimensions
    """
    
    def __init__(self, mappings_file: Union[str, Path] = None):
        self.configurations: Dict[str, DimensionConfiguration] = {}
        self._load_default_configurations()
        
        if mappings_file:
            self.load_mappings(mappings_file)
    
    def _load_default_configurations(self):
        """Load default dimension configurations."""
        
        # Share Capital
        self.configurations["share_capital"] = DimensionConfiguration(
            name="Share Capital",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ClassesOfShareCapitalAxis",
                    members={
                        "equity": "in-gaap:EquityShares1Member",
                        "preference": "in-gaap:PreferenceSharesMember",
                        "preference_cumulative": "in-gaap:CumulativePreferenceSharesMember",
                        "preference_non_cumulative": "in-gaap:NonCumulativePreferenceSharesMember",
                    }
                )
            ],
            context_id_pattern="Tab_{period}_{table}_1"
        )
        
        # Shareholders
        self.configurations["shareholders"] = DimensionConfiguration(
            name="Shareholders",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ClassesOfShareCapitalAxis",
                    members={"equity": "in-gaap:EquityShares1Member"}
                ),
                DimensionAxis(
                    axis="in-gaap:NameOfShareholderAxis",
                    is_typed=True,
                    typed_domain="in-gaap:NameOfShareholderDomain"
                )
            ],
            context_id_pattern="Tab_{period}_309_{index}"
        )
        
        # Borrowings (3-axis)
        self.configurations["borrowings"] = DimensionConfiguration(
            name="Borrowings",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ClassificationBasedOnTimePeriodAxis",
                    members={
                        "long_term": "in-gaap:LongTermMember",
                        "short_term": "in-gaap:ShortTermMember",
                    }
                ),
                DimensionAxis(
                    axis="in-gaap:ClassificationOfBorrowingsAxis",
                    members={
                        "from_banks": "in-gaap:LoansRepayableOnDemandFromBanksMember",
                        "from_directors": "in-gaap:LoansAndAdvancesFromDirectorsMember",
                        "from_related_parties": "in-gaap:LoansAndAdvancesFromRelatedPartiesMember",
                        "from_others": "in-gaap:LoansAndAdvancesFromOthersMember",
                        "term_loans": "in-gaap:TermLoansMember",
                        "deposits": "in-gaap:DepositsMember",
                        "debentures": "in-gaap:DebenturesMember",
                    }
                ),
                DimensionAxis(
                    axis="in-gaap:SubclassificationOfBorrowingsAxis",
                    members={
                        "secured": "in-gaap:SecuredBorrowingsMember",
                        "unsecured": "in-gaap:UnsecuredBorrowingsMember",
                    }
                )
            ],
            context_id_pattern="Tab_{period}_406_{index}"
        )
        
        # Fixed Assets / PPE (3-axis)
        self.configurations["fixed_assets"] = DimensionConfiguration(
            name="Fixed Assets",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ClassesOfTangibleAssetsAxis",
                    members={
                        "land": "in-gaap:LandMember",
                        "buildings": "in-gaap:BuildingsMember",
                        "plant_equipment": "in-gaap:PlantAndEquipmentMember",
                        "furniture": "in-gaap:FurnitureAndFixturesMember",
                        "vehicles": "in-gaap:VehiclesMember",
                        "office_equipment": "in-gaap:OfficeEquipmentMember",
                        "computers": "in-gaap:ComputerEquipmentMember",
                        "electrical": "in-gaap:ElectricalEquipmentMember",
                        "leasehold": "in-gaap:LeaseholdImprovementsMember",
                    }
                ),
                DimensionAxis(
                    axis="in-gaap:SubClassesOfTangibleAssetsAxis",
                    members={
                        "owned": "in-gaap:OwnedAssetsMember",
                        "leased": "in-gaap:LeasedAssetsMember",
                    }
                ),
                DimensionAxis(
                    axis="in-gaap:CarryingAmountAccumulatedDepreciationAndGrossCarryingAmountAxis",
                    members={
                        "gross": "in-gaap:GrossCarryingAmountMember",
                        "accumulated": "in-gaap:AccumulatedDepreciationAndImpairmentMember",
                    }
                )
            ],
            context_id_pattern="PPE_{asset_class}_{period}_{value_type}"
        )
        
        # Inventories
        self.configurations["inventories"] = DimensionConfiguration(
            name="Inventories",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ClassificationOfInventoriesAxis",
                    members={
                        "raw_materials": "in-gaap:RawMaterialsMember",
                        "work_in_progress": "in-gaap:WorkInProgressMember",
                        "finished_goods": "in-gaap:FinishedGoodsMember",
                        "stock_in_trade": "in-gaap:StockInTradeMember",
                        "stores_spares": "in-gaap:StoresAndSparesMember",
                        "loose_tools": "in-gaap:LooseToolsMember",
                        "packing_materials": "in-gaap:PackingMaterialsMember",
                    }
                )
            ],
            context_id_pattern="Tab_{period}_767_{index}"
        )
        
        # Loans and Advances (3-axis)
        self.configurations["loans_advances"] = DimensionConfiguration(
            name="Loans and Advances",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ClassificationBasedOnTimePeriodAxis",
                    members={
                        "long_term": "in-gaap:LongTermMember",
                        "short_term": "in-gaap:ShortTermMember",
                    }
                ),
                DimensionAxis(
                    axis="in-gaap:ClassificationOfLoansAndAdvancesAxis",
                    members={
                        "capital_advances": "in-gaap:CapitalAdvancesMember",
                        "security_deposits": "in-gaap:SecurityDepositsMember",
                        "loans_related_parties": "in-gaap:LoansAndAdvancesToRelatedPartiesMember",
                        "other_loans": "in-gaap:OtherLoansAndAdvancesMember",
                    }
                ),
                DimensionAxis(
                    axis="in-gaap:ClassificationOfAssetsBasedOnSecurityAxis",
                    members={
                        "secured": "in-gaap:SecuredConsideredGoodMember",
                        "unsecured_good": "in-gaap:UnsecuredConsideredGoodMember",
                        "doubtful": "in-gaap:DoubtfulMember",
                    }
                )
            ],
            context_id_pattern="Tab_{period}_667_{index}"
        )
        
        # Related Parties (typed dimension)
        self.configurations["related_parties"] = DimensionConfiguration(
            name="Related Parties",
            axes=[
                DimensionAxis(
                    axis="in-gaap:CategoriesOfRelatedPartiesAxis",
                    is_typed=True,
                    typed_domain="in-gaap:RelatedPartiesDomain"
                )
            ],
            context_id_pattern="RelatedPartiesDomain_{period}_{index}"
        )
        
        # Directors (typed dimension)
        self.configurations["directors"] = DimensionConfiguration(
            name="Directors",
            axes=[
                DimensionAxis(
                    axis="in-ca:KeyManagerialPersonnelsAndDirectorsAxis",
                    is_typed=True,
                    typed_domain="in-ca:KeyManagerialPersonnelsAndDirectorsDomain"
                )
            ],
            context_id_pattern="KeyManagerialPersonnelsAndDirectorsDomain_{period}_{index}"
        )
        
        # Auditors (typed dimension)
        self.configurations["auditors"] = DimensionConfiguration(
            name="Auditors",
            axes=[
                DimensionAxis(
                    axis="in-ca:AuditorsAxis",
                    is_typed=True,
                    typed_domain="in-ca:AuditorsDomain"
                )
            ],
            context_id_pattern="AuditorsDomain_{period}_{index}"
        )
        
        # Signing Directors for Financial Statements
        self.configurations["signing_directors_fs"] = DimensionConfiguration(
            name="Directors Signing Financial Statements",
            axes=[
                DimensionAxis(
                    axis="in-ca:DirectorsSigningFinancialStatementsAxis",
                    is_typed=True,
                    typed_domain="in-ca:DirectorsSigningFinancialStatementsDomain"
                )
            ],
            context_id_pattern="DirectorsSigningFinancialStatementsDomain_{period}_{index}"
        )
        
        # Signing Directors for Board Report
        self.configurations["signing_directors_br"] = DimensionConfiguration(
            name="Directors Signing Board Report",
            axes=[
                DimensionAxis(
                    axis="in-ca:DirectorsSigningBoardReportAxis",
                    is_typed=True,
                    typed_domain="in-ca:DirectorsSigningBoardReportDomain"
                )
            ],
            context_id_pattern="DirectorsSigningBoardReportDomain_{period}_{index}"
        )
        
        # Shareholding Pattern
        self.configurations["shareholding_pattern"] = DimensionConfiguration(
            name="Shareholding Pattern",
            axes=[
                DimensionAxis(
                    axis="in-ca:ShareholdingPatternAxis",
                    members={
                        "promoters": "in-ca:PromotersMember",
                        "indian": "in-ca:IndianMember",
                        "individual_huf": "in-ca:IndividualHUFMember",
                        "bodies_corporate": "in-ca:BodiesCorporateMember",
                        "foreign": "in-ca:ForeignMember",
                        "public": "in-ca:PublicShareholdingMember",
                        "institutions": "in-ca:InstitutionsMember",
                        "non_institutions": "in-ca:NonInstitutionsMember",
                        "custodians": "in-ca:CustodiansMember",
                    }
                )
            ],
            context_id_pattern="Tab_{period}_3631_{index}"
        )
        
        # Reserves
        self.configurations["reserves"] = DimensionConfiguration(
            name="Reserves",
            axes=[
                DimensionAxis(
                    axis="in-gaap:ComponentsOfReservesAxis",
                    members={
                        "capital_reserve": "in-gaap:CapitalReserveMember",
                        "securities_premium": "in-gaap:SecuritiesPremiumReserveMember",
                        "general_reserve": "in-gaap:GeneralReserveMember",
                        "surplus": "in-gaap:SurplusMember",
                        "revaluation_reserve": "in-gaap:RevaluationReserveMember",
                    }
                )
            ],
            context_id_pattern="Tab_{period}_338_{index}"
        )
    
    def load_mappings(self, file_path: Union[str, Path]):
        """Load additional dimension mappings from JSON file."""
        path = Path(file_path)
        if not path.exists():
            return
        
        with open(path, 'r') as f:
            data = json.load(f)
        
        for key, config in data.items():
            axes = []
            for axis_data in config.get("axes", []):
                axes.append(DimensionAxis(
                    axis=axis_data["axis"],
                    members=axis_data.get("members", {}),
                    is_typed=axis_data.get("is_typed", False),
                    typed_domain=axis_data.get("typed_domain")
                ))
            
            self.configurations[key] = DimensionConfiguration(
                name=config.get("name", key),
                axes=axes,
                context_id_pattern=config.get("context_id_pattern", "")
            )
    
    def get_configuration(self, category: str) -> Optional[DimensionConfiguration]:
        """Get dimension configuration for a category."""
        return self.configurations.get(category)
    
    def create_dimension_members(
        self,
        category: str,
        member_selections: Dict[str, str],
        typed_values: Dict[str, str] = None
    ) -> List[DimensionMember]:
        """
        Create dimension members for a context.
        
        Args:
            category: Dimension category (e.g., 'borrowings', 'fixed_assets')
            member_selections: Dict mapping axis key to member key
                              (e.g., {'time_period': 'long_term', 'borrowing_type': 'from_banks'})
            typed_values: Dict mapping axis to typed value for typed dimensions
        
        Returns:
            List of DimensionMember objects
        """
        config = self.configurations.get(category)
        if not config:
            return []
        
        typed_values = typed_values or {}
        members = []
        
        for axis in config.axes:
            if axis.is_typed:
                # Typed dimension
                typed_value = typed_values.get(axis.axis) or typed_values.get(category, "1")
                members.append(DimensionMember(
                    axis=axis.axis,
                    is_typed=True,
                    typed_domain=axis.typed_domain,
                    typed_value=str(typed_value)
                ))
            else:
                # Explicit dimension - find matching member
                for key, member_key in member_selections.items():
                    if member_key in axis.members:
                        members.append(DimensionMember(
                            axis=axis.axis,
                            member=axis.members[member_key],
                            is_typed=False
                        ))
                        break
        
        return members
    
    def get_ppe_dimensions(
        self,
        asset_class: str,
        ownership: str = "owned",
        value_type: str = "gross"
    ) -> List[DimensionMember]:
        """
        Create dimension members for PPE/Fixed Assets context.
        
        Args:
            asset_class: Asset class key (e.g., 'plant_equipment', 'buildings')
            ownership: 'owned' or 'leased'
            value_type: 'gross' or 'accumulated'
        
        Returns:
            List of DimensionMember objects
        """
        config = self.configurations.get("fixed_assets")
        if not config:
            return []
        
        members = []
        
        # Asset class axis
        asset_axis = config.axes[0]
        if asset_class in asset_axis.members:
            members.append(DimensionMember(
                axis=asset_axis.axis,
                member=asset_axis.members[asset_class]
            ))
        
        # Ownership axis
        ownership_axis = config.axes[1]
        if ownership in ownership_axis.members:
            members.append(DimensionMember(
                axis=ownership_axis.axis,
                member=ownership_axis.members[ownership]
            ))
        
        # Value type axis
        value_axis = config.axes[2]
        if value_type in value_axis.members:
            members.append(DimensionMember(
                axis=value_axis.axis,
                member=value_axis.members[value_type]
            ))
        
        return members
    
    def get_borrowing_dimensions(
        self,
        time_period: str,
        borrowing_type: str,
        security: str
    ) -> List[DimensionMember]:
        """
        Create dimension members for borrowings context.
        
        Args:
            time_period: 'long_term' or 'short_term'
            borrowing_type: e.g., 'from_banks', 'from_directors'
            security: 'secured' or 'unsecured'
        
        Returns:
            List of DimensionMember objects
        """
        config = self.configurations.get("borrowings")
        if not config:
            return []
        
        members = []
        
        # Time period axis
        if time_period in config.axes[0].members:
            members.append(DimensionMember(
                axis=config.axes[0].axis,
                member=config.axes[0].members[time_period]
            ))
        
        # Borrowing type axis
        if borrowing_type in config.axes[1].members:
            members.append(DimensionMember(
                axis=config.axes[1].axis,
                member=config.axes[1].members[borrowing_type]
            ))
        
        # Security axis
        if security in config.axes[2].members:
            members.append(DimensionMember(
                axis=config.axes[2].axis,
                member=config.axes[2].members[security]
            ))
        
        return members
    
    def get_typed_dimension(
        self,
        category: str,
        index: int
    ) -> List[DimensionMember]:
        """
        Create typed dimension member.
        
        Args:
            category: Category with typed dimension (e.g., 'directors', 'related_parties')
            index: Index/number for the typed value
        
        Returns:
            List with single DimensionMember
        """
        config = self.configurations.get(category)
        if not config or not config.axes:
            return []
        
        axis = config.axes[0]
        if not axis.is_typed:
            return []
        
        return [DimensionMember(
            axis=axis.axis,
            is_typed=True,
            typed_domain=axis.typed_domain,
            typed_value=str(index)
        )]
    
    def get_all_member_keys(self, category: str) -> Dict[str, List[str]]:
        """Get all available member keys for a category."""
        config = self.configurations.get(category)
        if not config:
            return {}
        
        result = {}
        for i, axis in enumerate(config.axes):
            if not axis.is_typed:
                result[f"axis_{i}"] = list(axis.members.keys())
        
        return result


def save_default_dimension_mappings(output_path: Union[str, Path]):
    """Save default dimension mappings to JSON for reference."""
    mapper = DimensionMapper()
    
    output = {}
    for key, config in mapper.configurations.items():
        output[key] = {
            "name": config.name,
            "context_id_pattern": config.context_id_pattern,
            "axes": [
                {
                    "axis": axis.axis,
                    "members": axis.members,
                    "is_typed": axis.is_typed,
                    "typed_domain": axis.typed_domain
                }
                for axis in config.axes
            ]
        }
    
    with open(output_path, 'w') as f:
        json.dump(output, f, indent=2)

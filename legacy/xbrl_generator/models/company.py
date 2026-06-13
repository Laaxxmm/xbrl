"""
Company Configuration Models

Data models for company-specific configuration used in XBRL generation.
These models handle validation and serialization of company data.
"""

from datetime import date
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, field
import re


@dataclass
class Address:
    """Company registered address."""
    line1: str
    line2: str = ""
    city: str = ""
    state: str = ""
    pincode: str = ""
    country: str = "INDIA"
    
    def to_full_address(self) -> str:
        """Convert to full address string."""
        parts = [self.line1]
        if self.line2:
            parts.append(self.line2)
        if self.city:
            parts.append(self.city)
        if self.state:
            parts.append(self.state)
        if self.pincode:
            parts.append(self.pincode)
        if self.country:
            parts.append(self.country)
        return ", ".join(parts)


@dataclass
class Director:
    """Director information."""
    din: str
    name: str
    date_of_appointment: date
    designation: str = "Director"
    date_of_cessation: Optional[date] = None
    is_signing_director: bool = False
    is_signing_board_report: bool = False
    category: str = "Non-Executive"
    
    def __post_init__(self):
        """Validate DIN format."""
        if not re.match(r'^\d{8}$', self.din):
            raise ValueError(f'DIN must be 8 digits, got: {self.din}')


@dataclass
class Shareholder:
    """Shareholder information."""
    name: str
    category: str
    shares_held_cy: int
    percentage_cy: float
    sub_category: str = ""
    shares_held_py: int = 0
    percentage_py: float = 0.0
    pan: str = ""


@dataclass
class Auditor:
    """Auditor information."""
    firm_name: str
    firm_registration_number: str
    auditor_name: str
    membership_number: str
    audit_report_date: date
    address: str = ""
    audit_qualification: str = "Unqualified"


@dataclass
class ReportingPeriod:
    """Financial reporting period configuration."""
    cy_start: date
    cy_end: date
    py_start: date
    py_end: date
    ppy_end: date = None

    def __post_init__(self):
        """Validate dates."""
        if self.cy_start and self.cy_end and self.cy_end <= self.cy_start:
            raise ValueError('Current year end must be after start')
        # Auto-calculate ppy_end if not provided (1 year before py_start)
        if self.ppy_end is None and self.py_start:
            from datetime import timedelta
            self.ppy_end = self.py_start - timedelta(days=1)
    
    def get_duration_cy(self) -> tuple:
        """Get current year duration as (start, end) tuple."""
        return (self.cy_start, self.cy_end)
    
    def get_duration_py(self) -> tuple:
        """Get previous year duration as (start, end) tuple."""
        return (self.py_start, self.py_end)


@dataclass
class ShareClass:
    """Share class details."""
    share_type: str = "Equity"
    face_value: float = 10.0
    authorized_shares: int = 0
    authorized_amount: float = 0.0
    issued_shares_cy: int = 0
    issued_shares_py: int = 0
    subscribed_shares_cy: int = 0
    subscribed_shares_py: int = 0
    paid_up_shares_cy: int = 0
    paid_up_shares_py: int = 0


@dataclass
class ShareCapitalConfig:
    """Share capital configuration."""
    equity_shares: ShareClass = field(default_factory=ShareClass)
    preference_shares: Optional[ShareClass] = None


@dataclass
class RelatedParty:
    """Related party information."""
    name: str
    relationship: str
    description: str = ""
    transactions: List[dict] = field(default_factory=list)


@dataclass
class PrincipalBusiness:
    """Principal business activity."""
    nic_code: str
    description: str
    percentage_of_turnover: float = 100.0


@dataclass
class CompanyConfig:
    """
    Complete company configuration for XBRL generation.
    
    This is the main configuration model that holds all company-specific
    information needed to generate an XBRL instance document.
    """
    # Basic company information
    cin: str
    name: str
    registered_address: Address
    incorporation_date: date
    roc: str
    reporting_period: ReportingPeriod
    
    # Company classification
    company_type: str = "Private"
    category: str = "Company limited by Shares"
    sub_category: str = "Non-govt company"
    class_of_company: str = "Private"
    
    # Contact information
    email: str = ""
    phone: str = ""
    website: str = ""
    
    # Share capital
    share_capital: ShareCapitalConfig = field(default_factory=ShareCapitalConfig)
    
    # People
    directors: List[Director] = field(default_factory=list)
    shareholders: List[Shareholder] = field(default_factory=list)
    auditor: Optional[Auditor] = None
    
    # Related parties
    related_parties: List[RelatedParty] = field(default_factory=list)
    
    # Business activity
    principal_business: Optional[PrincipalBusiness] = None
    
    # Meeting dates
    agm_date: Optional[date] = None
    board_meeting_date: Optional[date] = None
    
    # Additional flags
    is_listed: bool = False
    is_sme: bool = False
    has_subsidiary: bool = False
    
    def __post_init__(self):
        """Validate CIN format."""
        if not re.match(r'^[A-Z]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}$', self.cin):
            raise ValueError(f'Invalid CIN format: {self.cin}')
    
    def get_signing_directors(self) -> List[Director]:
        """Get directors who sign financial statements."""
        return [d for d in self.directors if d.is_signing_director]
    
    def get_board_report_signers(self) -> List[Director]:
        """Get directors who sign board report."""
        return [d for d in self.directors if d.is_signing_board_report]
    
    def get_promoter_shareholders(self) -> List[Shareholder]:
        """Get promoter category shareholders."""
        return [s for s in self.shareholders if s.category.lower() == "promoter"]
    
    def get_major_shareholders(self, threshold: float = 5.0) -> List[Shareholder]:
        """Get shareholders holding more than threshold percent."""
        return [s for s in self.shareholders if s.percentage_cy >= threshold]


# =============================================================================
# FACTORY FUNCTIONS
# =============================================================================

def create_company_config_from_dict(data: dict) -> CompanyConfig:
    """Create CompanyConfig from dictionary (e.g., from JSON)."""
    # Parse nested objects
    address_data = data.get('registered_address', {})
    if isinstance(address_data, dict):
        address = Address(**address_data)
    else:
        address = address_data
    
    period_data = data.get('reporting_period', {})
    if isinstance(period_data, dict):
        # Convert string dates if needed
        for key in ['cy_start', 'cy_end', 'py_start', 'py_end', 'ppy_end']:
            if key in period_data and isinstance(period_data[key], str) and period_data[key]:
                period_data[key] = date.fromisoformat(period_data[key])
            elif key in period_data and isinstance(period_data[key], str) and not period_data[key]:
                del period_data[key]
        period = ReportingPeriod(**period_data)
    else:
        period = period_data
    
    # Parse incorporation date
    inc_date = data.get('incorporation_date')
    if isinstance(inc_date, str) and inc_date:
        inc_date = date.fromisoformat(inc_date)
    elif isinstance(inc_date, str) and not inc_date:
        inc_date = None
    
    # Parse directors
    directors = []
    for d in data.get('directors', []):
        if isinstance(d, dict):
            if isinstance(d.get('date_of_appointment'), str) and d['date_of_appointment']:
                d['date_of_appointment'] = date.fromisoformat(d['date_of_appointment'])
            elif isinstance(d.get('date_of_appointment'), str) and not d['date_of_appointment']:
                d['date_of_appointment'] = None
            if d.get('date_of_cessation') and isinstance(d['date_of_cessation'], str):
                d['date_of_cessation'] = date.fromisoformat(d['date_of_cessation'])
            directors.append(Director(**d))
        else:
            directors.append(d)
    
    # Parse shareholders
    shareholders = []
    for s in data.get('shareholders', []):
        if isinstance(s, dict):
            shareholders.append(Shareholder(**s))
        else:
            shareholders.append(s)
    
    # Parse auditor
    auditor = None
    auditor_data = data.get('auditor')
    if auditor_data:
        if isinstance(auditor_data, dict):
            if isinstance(auditor_data.get('audit_report_date'), str) and auditor_data['audit_report_date']:
                auditor_data['audit_report_date'] = date.fromisoformat(auditor_data['audit_report_date'])
            elif isinstance(auditor_data.get('audit_report_date'), str) and not auditor_data['audit_report_date']:
                auditor_data['audit_report_date'] = None
            auditor = Auditor(**auditor_data)
        else:
            auditor = auditor_data
    
    # Parse share capital
    share_capital_data = data.get('share_capital', {})
    if isinstance(share_capital_data, dict):
        equity = share_capital_data.get('equity_shares', {})
        if isinstance(equity, dict):
            equity = ShareClass(**equity)
        pref = share_capital_data.get('preference_shares')
        if pref and isinstance(pref, dict):
            pref = ShareClass(**pref)
        share_capital = ShareCapitalConfig(equity_shares=equity, preference_shares=pref)
    else:
        share_capital = share_capital_data or ShareCapitalConfig()
    
    # Parse related parties
    related_parties = []
    for rp in data.get('related_parties', []):
        if isinstance(rp, dict):
            related_parties.append(RelatedParty(**rp))
        else:
            related_parties.append(rp)
    
    # Parse principal business
    principal_business = None
    pb_data = data.get('principal_business')
    if pb_data and isinstance(pb_data, dict):
        principal_business = PrincipalBusiness(**pb_data)
    
    # Parse optional dates
    agm_date = data.get('agm_date')
    if agm_date and isinstance(agm_date, str):
        agm_date = date.fromisoformat(agm_date)
    
    board_meeting_date = data.get('board_meeting_date')
    if board_meeting_date and isinstance(board_meeting_date, str):
        board_meeting_date = date.fromisoformat(board_meeting_date)
    
    return CompanyConfig(
        cin=data['cin'],
        name=data['name'],
        registered_address=address,
        incorporation_date=inc_date,
        roc=data.get('roc', ''),
        reporting_period=period,
        company_type=data.get('company_type', 'Private'),
        category=data.get('category', 'Company limited by Shares'),
        sub_category=data.get('sub_category', 'Non-govt company'),
        class_of_company=data.get('class_of_company', 'Private'),
        email=data.get('email', ''),
        phone=data.get('phone', ''),
        website=data.get('website', ''),
        share_capital=share_capital,
        directors=directors,
        shareholders=shareholders,
        auditor=auditor,
        related_parties=related_parties,
        principal_business=principal_business,
        agm_date=agm_date,
        board_meeting_date=board_meeting_date,
        is_listed=data.get('is_listed', False),
        is_sme=data.get('is_sme', False),
        has_subsidiary=data.get('has_subsidiary', False)
    )


def create_sample_company_config() -> CompanyConfig:
    """Create a sample company configuration for testing."""
    return CompanyConfig(
        cin="U51909KA2021PTC153732",
        name="SAMPLE COMPANY PRIVATE LIMITED",
        registered_address=Address(
            line1="123 Sample Street",
            city="Bengaluru",
            state="Karnataka",
            pincode="560001"
        ),
        incorporation_date=date(2021, 10, 28),
        roc="ROC-BENGALURU",
        reporting_period=ReportingPeriod(
            cy_start=date(2024, 4, 1),
            cy_end=date(2025, 3, 31),
            py_start=date(2023, 4, 1),
            py_end=date(2024, 3, 31),
            ppy_end=date(2023, 3, 31)
        ),
        directors=[
            Director(
                din="12345678",
                name="Sample Director",
                date_of_appointment=date(2021, 10, 28),
                is_signing_director=True
            )
        ]
    )

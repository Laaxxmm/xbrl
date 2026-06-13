"""
Configuration Parser

Parses company configuration from JSON or YAML files.
"""

import json
from pathlib import Path
from typing import Union
from datetime import date, datetime

import yaml

from ..models.company import (
    CompanyConfig, Address, Director, Shareholder, Auditor, ReportingPeriod,
    create_company_config_from_dict
)


def parse_date(value: Union[str, date, datetime]) -> date:
    """Parse a date from various formats."""
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        # Try ISO format first
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            pass
        # Try common formats
        for fmt in ["%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"]:
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue
        raise ValueError(f"Cannot parse date: {value}")
    raise TypeError(f"Expected date, got {type(value)}")


def _convert_dates_in_dict(d: dict) -> dict:
    """Recursively convert date strings in a dictionary."""
    date_fields = {
        "incorporation_date", "date_of_appointment", "date_of_cessation",
        "audit_report_date", "agm_date", "board_meeting_date",
        "cy_start", "cy_end", "py_start", "py_end", "ppy_end",
        "start", "end"
    }
    
    result = {}
    for key, value in d.items():
        if isinstance(value, dict):
            result[key] = _convert_dates_in_dict(value)
        elif isinstance(value, list):
            result[key] = [
                _convert_dates_in_dict(item) if isinstance(item, dict) else item
                for item in value
            ]
        elif key in date_fields and value:
            result[key] = parse_date(value)
        else:
            result[key] = value
    
    return result


def _transform_config_structure(data: dict) -> dict:
    """
    Transform input config structure to match CompanyConfig model.
    
    Handles various input formats and normalizes them.
    """
    result = data.copy()
    
    # Handle nested reporting_period structure
    if "reporting_period" in result:
        rp = result["reporting_period"]
        if "current_year" in rp:
            result["reporting_period"] = {
                "cy_start": rp["current_year"]["start"],
                "cy_end": rp["current_year"]["end"],
                "py_start": rp["previous_year"]["start"],
                "py_end": rp["previous_year"]["end"],
                "ppy_end": rp.get("previous_previous_year_end", rp["previous_year"]["start"])
            }
    
    # Handle company type variations
    if "type" in result and "company_type" not in result:
        result["company_type"] = result.pop("type")
    
    # Handle address variations
    if "registered_address" in result and isinstance(result["registered_address"], str):
        result["registered_address"] = {"line1": result["registered_address"]}
    
    return result


class ConfigParser:
    """Parser for company configuration files."""
    
    @staticmethod
    def parse(file_path: Union[str, Path]) -> CompanyConfig:
        """
        Parse company configuration from a file.
        
        Args:
            file_path: Path to JSON or YAML configuration file
        
        Returns:
            CompanyConfig object
        """
        path = Path(file_path)
        
        if not path.exists():
            raise FileNotFoundError(f"Configuration file not found: {path}")
        
        # Load based on extension
        with open(path, 'r', encoding='utf-8') as f:
            if path.suffix.lower() in ['.yaml', '.yml']:
                data = yaml.safe_load(f)
            else:  # Assume JSON
                data = json.load(f)
        
        return ConfigParser.parse_dict(data)
    
    @staticmethod
    def parse_dict(data: dict) -> CompanyConfig:
        """
        Parse company configuration from a dictionary.
        
        Args:
            data: Configuration dictionary
        
        Returns:
            CompanyConfig object
        """
        # Transform structure if needed
        data = _transform_config_structure(data)
        
        # Convert date strings
        data = _convert_dates_in_dict(data)
        
        # Create and return CompanyConfig using factory function
        return create_company_config_from_dict(data)
    
    @staticmethod
    def parse_json_string(json_string: str) -> CompanyConfig:
        """
        Parse company configuration from a JSON string.
        
        Args:
            json_string: JSON string containing configuration
        
        Returns:
            CompanyConfig object
        """
        data = json.loads(json_string)
        return ConfigParser.parse_dict(data)
    
    @staticmethod
    def validate(file_path: Union[str, Path]) -> list:
        """
        Validate a configuration file without fully parsing.
        
        Returns list of validation errors (empty if valid).
        """
        errors = []
        
        try:
            config = ConfigParser.parse(file_path)
            
            # Additional validation checks
            if not config.directors:
                errors.append("At least one director is required")
            
            if not any(d.is_signing_director for d in config.directors):
                errors.append("At least one signing director is required")
            
            if config.auditor is None:
                errors.append("Auditor information is required")
                
        except Exception as e:
            errors.append(f"Parse error: {str(e)}")
        
        return errors


def create_config_template() -> dict:
    """
    Create a template configuration dictionary.
    
    Returns:
        Dictionary with all required fields and sample values
    """
    return {
        "cin": "U12345XX0000XXX000000",
        "name": "COMPANY NAME PRIVATE LIMITED",
        "registered_address": {
            "line1": "Address Line 1",
            "line2": "Address Line 2",
            "city": "City",
            "state": "State",
            "pincode": "000000",
            "country": "INDIA"
        },
        "incorporation_date": "2020-01-01",
        "company_type": "Private",
        "category": "Company limited by Shares",
        "sub_category": "Non-govt company",
        "roc": "ROC-CITY",
        "email": "company@example.com",
        "phone": "1234567890",
        
        "reporting_period": {
            "current_year": {
                "start": "2024-04-01",
                "end": "2025-03-31"
            },
            "previous_year": {
                "start": "2023-04-01",
                "end": "2024-03-31"
            },
            "previous_previous_year_end": "2023-03-31"
        },
        
        "share_capital": {
            "equity_shares": {
                "share_type": "Equity",
                "face_value": 10,
                "authorized_shares": 100000,
                "authorized_amount": 1000000,
                "issued_shares_cy": 10000,
                "issued_shares_py": 10000,
                "paid_up_shares_cy": 10000,
                "paid_up_shares_py": 10000
            }
        },
        
        "directors": [
            {
                "din": "00000000",
                "name": "DIRECTOR NAME",
                "designation": "Director",
                "date_of_appointment": "2020-01-01",
                "is_signing_director": True,
                "is_signing_board_report": True
            }
        ],
        
        "shareholders": [
            {
                "name": "SHAREHOLDER NAME",
                "category": "Promoter",
                "shares_held_cy": 5000,
                "shares_held_py": 5000,
                "percentage_cy": 50.0,
                "percentage_py": 50.0
            }
        ],
        
        "auditor": {
            "firm_name": "Audit Firm Name",
            "firm_registration_number": "000000X",
            "auditor_name": "CA Auditor Name",
            "membership_number": "000000",
            "address": "Auditor Address",
            "audit_report_date": "2025-09-30"
        },
        
        "agm_date": "2025-09-30",
        "board_meeting_date": "2025-09-15",
        
        "principal_business": {
            "nic_code": "00000",
            "description": "Business Description",
            "percentage_of_turnover": 100
        }
    }


def save_config_template(output_path: Union[str, Path], format: str = "json"):
    """
    Save a configuration template to file.
    
    Args:
        output_path: Path to save the template
        format: "json" or "yaml"
    """
    template = create_config_template()
    path = Path(output_path)
    
    with open(path, 'w', encoding='utf-8') as f:
        if format.lower() == "yaml":
            yaml.dump(template, f, default_flow_style=False, allow_unicode=True)
        else:
            json.dump(template, f, indent=2, ensure_ascii=False)

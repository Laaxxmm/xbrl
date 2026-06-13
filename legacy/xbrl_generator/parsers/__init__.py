"""Parsers module for XBRL Generator."""

from .config_parser import (
    ConfigParser,
    create_config_template,
    save_config_template,
)

from .excel_parser import (
    FinancialDataRow,
    ExcelParser,
    create_excel_template,
)

from .smart_excel_parser import (
    SmartExcelParser,
    detect_excel_format,
)

__all__ = [
    "ConfigParser",
    "create_config_template",
    "save_config_template",
    "FinancialDataRow",
    "ExcelParser",
    "create_excel_template",
    "SmartExcelParser",
    "detect_excel_format",
]

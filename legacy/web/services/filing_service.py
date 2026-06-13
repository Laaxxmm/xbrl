import json
import sys
from pathlib import Path

project_root = str(Path(__file__).resolve().parent.parent.parent)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from xbrl_generator import XBRLGenerator
from xbrl_generator.validators.business_rules import BusinessRulesValidator


def validate_config_json(config_json_str):
    """Validate company config JSON string. Returns list of error strings."""
    errors = []
    try:
        data = json.loads(config_json_str)
    except json.JSONDecodeError as e:
        return [f"Invalid JSON: {e}"]

    required = ["cin", "name", "reporting_period"]
    for field in required:
        if field not in data:
            errors.append(f"Missing required field: {field}")

    if "cin" in data:
        cin = data["cin"]
        if len(cin) != 21:
            errors.append(f"CIN must be 21 characters (got {len(cin)}).")

    if "reporting_period" in data:
        rp = data["reporting_period"]
        for f in ["cy_start", "cy_end", "py_start", "py_end"]:
            if f not in rp:
                errors.append(f"Missing reporting_period.{f}")

    return errors


def validate_filing(config_json_str, excel_path):
    """Run validation without generating. Returns dict with errors/warnings/info."""
    data = json.loads(config_json_str)
    generator = XBRLGenerator(data)
    generator.load_financial_data(excel_path)
    generator.generate_contexts()
    generator.generate_company_facts()

    all_facts = generator.fact_generator.get_all_facts()
    validator = BusinessRulesValidator(all_facts)
    validator.validate_all()

    return {
        "is_valid": validator.is_valid(),
        "errors": [_format_error(e) for e in validator.get_errors()],
        "warnings": [_format_error(e) for e in validator.get_warnings()],
        "info": [_format_error(e) for e in validator.get_info()],
        "fact_count": len(all_facts),
        "context_count": len(generator.contexts),
        "summary": validator.get_summary(),
    }


def generate_xbrl(config_json_str, excel_path, output_path,
                  directors_report_path=None, auditors_report_path=None,
                  accounting_policies_path=None):
    """Generate XBRL XML. Returns GenerationResult."""
    data = json.loads(config_json_str)
    generator = XBRLGenerator(data)

    # Set DOCX paths if provided
    if any([directors_report_path, auditors_report_path, accounting_policies_path]):
        generator.set_docx_paths(
            directors_report=directors_report_path,
            auditors_report=auditors_report_path,
            accounting_policies=accounting_policies_path,
        )

    generator.load_financial_data(excel_path)
    result = generator.generate(output_path, validate_first=False)
    return result


def _format_error(error):
    """Convert ValidationError to dict."""
    return {
        "code": error.code,
        "message": error.message,
        "severity": error.severity.value,
        "element": error.element,
        "context": error.context,
    }

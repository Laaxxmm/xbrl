import uuid
from pathlib import Path
from werkzeug.utils import secure_filename
from flask import current_app

ALLOWED_EXCEL = {".xlsx", ".xls"}
ALLOWED_DOCX = {".docx", ".doc"}


def save_upload(file, subfolder):
    """Save uploaded file to uploads/<subfolder>/ with unique name. Returns path string."""
    upload_folder = current_app.config["UPLOAD_FOLDER"]
    filename = secure_filename(file.filename)
    ext = Path(filename).suffix.lower()
    unique_name = f"{uuid.uuid4().hex[:12]}_{filename}"
    dest = upload_folder / subfolder / unique_name
    file.save(str(dest))
    return str(dest)


def validate_excel(file):
    """Check file is a valid Excel file. Returns error string or None."""
    if not file or not file.filename:
        return "No file selected."
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXCEL:
        return f"Invalid file type '{ext}'. Upload .xlsx or .xls."
    return None


def validate_docx(file):
    """Check file is a valid Word document. Returns error string or None."""
    if not file or not file.filename:
        return None
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_DOCX:
        return f"Invalid file type '{ext}'. Upload .docx or .doc."
    return None


def get_excel_sheet_info(filepath):
    """Get sheet names and row counts from Excel file."""
    import sys
    project_root = str(Path(__file__).resolve().parent.parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    from xbrl_generator.parsers.smart_excel_parser import detect_excel_format, SmartExcelParser
    from xbrl_generator.parsers.excel_parser import ExcelParser

    try:
        fmt = detect_excel_format(filepath)

        if fmt == "real_fs":
            parser = SmartExcelParser(filepath)
            result = parser.parse_all()
            report = parser.get_extraction_report()
            info = {"format": "real_fs"}
            for sheet_type, rows in result.items():
                mapped = sum(1 for r in rows if r.xbrl_element)
                unmapped = sum(1 for r in rows if not r.xbrl_element)
                info[sheet_type] = {"total": len(rows), "mapped": mapped, "unmapped": unmapped}
            info["extraction_report"] = report
            parser.close()
            return info
        else:
            parser = ExcelParser(filepath)
            sheets = parser.get_available_sheets()
            info = {"format": "template"}
            for sheet in sheets:
                try:
                    if sheet == "fixed_assets":
                        rows = parser.parse_fixed_assets()
                        info[sheet] = len(rows)
                    else:
                        rows = parser.parse_standard_sheet(sheet)
                        info[sheet] = len(rows)
                except Exception:
                    info[sheet] = 0
            parser.close()
            return info
    except Exception as e:
        return {"error": str(e)}

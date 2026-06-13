import json
from pathlib import Path
from flask import (
    Blueprint, render_template, redirect, url_for, flash,
    request, current_app, send_file, session
)
from flask_login import login_required, current_user
from ..extensions import db
from ..models.company import Company
from ..models.filing import Filing
from ..services import upload_service, filing_service

wizard_bp = Blueprint("wizard", __name__, url_prefix="/filing")


@wizard_bp.route("/step1", methods=["GET", "POST"])
@wizard_bp.route("/step1/<filing_id>", methods=["GET", "POST"])
@login_required
def step1(filing_id=None):
    filing = None
    company = None
    config_data = {}

    if filing_id:
        filing = Filing.query.filter_by(id=filing_id).first()
        if filing:
            company = filing.company
            config_data = json.loads(company.config_json)
    elif request.args.get("company_id"):
        company = Company.query.filter_by(
            id=request.args["company_id"], user_id=current_user.id
        ).first()
        if company:
            config_data = json.loads(company.config_json)

    if request.method == "POST":
        config_data = _build_config_from_form(request.form)

        errors = filing_service.validate_config_json(json.dumps(config_data))
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("wizard/step1_company.html",
                                   config=config_data, filing=filing, step=1)

        cin = config_data.get("cin", "")
        name = config_data.get("name", "")
        config_json_str = json.dumps(config_data, default=str)

        if company:
            company.cin = cin
            company.name = name
            company.config_json = config_json_str
        else:
            company = Company(
                user_id=current_user.id,
                cin=cin,
                name=name,
                config_json=config_json_str,
            )
            db.session.add(company)

        db.session.flush()

        if not filing:
            fy = _get_financial_year(config_data)
            filing = Filing(company_id=company.id, financial_year=fy, status="draft")
            db.session.add(filing)

        db.session.commit()
        session["filing_id"] = filing.id
        return redirect(url_for("wizard.step2", filing_id=filing.id))

    return render_template("wizard/step1_company.html",
                           config=config_data, filing=filing, step=1)


@wizard_bp.route("/step2/<filing_id>", methods=["GET", "POST"])
@login_required
def step2(filing_id):
    filing = _get_filing_or_404(filing_id)
    sheet_info = None

    if request.method == "POST":
        file = request.files.get("excel_file")
        error = upload_service.validate_excel(file)
        if error:
            flash(error, "error")
            return render_template("wizard/step2_financials.html",
                                   filing=filing, sheet_info=sheet_info, step=2)

        filepath = upload_service.save_upload(file, "excel")
        filing.excel_path = filepath
        db.session.commit()

        sheet_info = upload_service.get_excel_sheet_info(filepath)
        if "error" in sheet_info:
            flash(f"Error reading Excel: {sheet_info['error']}", "error")
            sheet_info = None

    elif filing.excel_path and Path(filing.excel_path).exists():
        sheet_info = upload_service.get_excel_sheet_info(filing.excel_path)

    return render_template("wizard/step2_financials.html",
                           filing=filing, sheet_info=sheet_info, step=2)


@wizard_bp.route("/step2/<filing_id>/upload", methods=["POST"])
@login_required
def upload_excel(filing_id):
    """HTMX endpoint for Excel upload."""
    filing = _get_filing_or_404(filing_id)
    file = request.files.get("excel_file")
    error = upload_service.validate_excel(file)
    if error:
        return f'<div class="text-red-600 text-sm">{error}</div>'

    filepath = upload_service.save_upload(file, "excel")
    filing.excel_path = filepath
    db.session.commit()

    sheet_info = upload_service.get_excel_sheet_info(filepath)
    return render_template("wizard/partials/sheet_info.html", sheet_info=sheet_info)


@wizard_bp.route("/step3/<filing_id>", methods=["GET", "POST"])
@login_required
def step3(filing_id):
    filing = _get_filing_or_404(filing_id)

    if request.method == "POST":
        for field, subfolder, attr in [
            ("docx_directors", "docx", "docx_directors_path"),
            ("docx_auditors", "docx", "docx_auditors_path"),
            ("docx_policies", "docx", "docx_policies_path"),
        ]:
            file = request.files.get(field)
            if file and file.filename:
                error = upload_service.validate_docx(file)
                if error:
                    flash(error, "error")
                    continue
                filepath = upload_service.save_upload(file, subfolder)
                setattr(filing, attr, filepath)

        db.session.commit()
        return redirect(url_for("wizard.step4", filing_id=filing.id))

    return render_template("wizard/step3_reports.html", filing=filing, step=3)


@wizard_bp.route("/step4/<filing_id>", methods=["GET"])
@login_required
def step4(filing_id):
    filing = _get_filing_or_404(filing_id)
    validation = None

    if filing.excel_path:
        try:
            config_json = filing.company.config_json
            validation = filing_service.validate_filing(config_json, filing.excel_path)
            filing.validation_result = json.dumps(validation)
            filing.context_count = validation.get("context_count", 0)
            filing.fact_count = validation.get("fact_count", 0)
            filing.status = "validating"
            db.session.commit()
        except Exception as e:
            flash(f"Validation error: {e}", "error")
            validation = {"errors": [{"message": str(e), "code": "EXCEPTION", "severity": "error"}],
                          "warnings": [], "info": [], "is_valid": False,
                          "fact_count": 0, "context_count": 0}
    else:
        flash("No financial data uploaded. Go back to Step 2.", "error")

    return render_template("wizard/step4_validate.html",
                           filing=filing, validation=validation, step=4)


@wizard_bp.route("/step4/<filing_id>/validate", methods=["POST"])
@login_required
def run_validation(filing_id):
    """HTMX endpoint for re-running validation."""
    filing = _get_filing_or_404(filing_id)
    try:
        config_json = filing.company.config_json
        validation = filing_service.validate_filing(config_json, filing.excel_path)
        filing.validation_result = json.dumps(validation)
        filing.context_count = validation.get("context_count", 0)
        filing.fact_count = validation.get("fact_count", 0)
        db.session.commit()
    except Exception as e:
        validation = {"errors": [{"message": str(e), "code": "EXCEPTION", "severity": "error"}],
                      "warnings": [], "info": [], "is_valid": False,
                      "fact_count": 0, "context_count": 0}
    return render_template("wizard/partials/validation_results.html", validation=validation)


@wizard_bp.route("/step5/<filing_id>", methods=["GET", "POST"])
@login_required
def step5(filing_id):
    filing = _get_filing_or_404(filing_id)

    if request.method == "POST":
        try:
            output_dir = current_app.config["UPLOAD_FOLDER"] / "output"
            output_path = output_dir / f"{filing.id}.xml"

            result = filing_service.generate_xbrl(
                filing.company.config_json,
                filing.excel_path,
                str(output_path),
                directors_report_path=filing.docx_directors_path,
                auditors_report_path=filing.docx_auditors_path,
            )

            filing.output_xml_path = str(output_path)
            filing.context_count = result.context_count
            filing.fact_count = result.fact_count
            filing.status = "generated"
            db.session.commit()

            flash("XBRL generated successfully!", "success")
        except Exception as e:
            filing.status = "failed"
            db.session.commit()
            flash(f"Generation failed: {e}", "error")

    return render_template("wizard/step5_generate.html", filing=filing, step=5)


@wizard_bp.route("/download/<filing_id>")
@login_required
def download(filing_id):
    filing = _get_filing_or_404(filing_id)
    if not filing.output_xml_path or not Path(filing.output_xml_path).exists():
        flash("No generated file found.", "error")
        return redirect(url_for("dashboard.index"))

    filename = f"{filing.company.cin}_{filing.financial_year}.xml"
    return send_file(filing.output_xml_path, as_attachment=True, download_name=filename)


@wizard_bp.route("/template/excel")
@login_required
def download_template():
    template_path = Path(__file__).resolve().parent.parent.parent / "xbrl_generator" / "templates" / "financial_data_template.xlsx"
    if template_path.exists():
        return send_file(str(template_path), as_attachment=True, download_name="financial_data_template.xlsx")
    flash("Template file not found.", "error")
    return redirect(url_for("dashboard.index"))


def _get_filing_or_404(filing_id):
    filing = Filing.query.filter_by(id=filing_id).first_or_404()
    if filing.company.user_id != current_user.id:
        from flask import abort
        abort(403)
    return filing


def _get_financial_year(config_data):
    rp = config_data.get("reporting_period", {})
    cy_end = rp.get("cy_end", "")
    if cy_end:
        parts = cy_end.split("-")
        if len(parts) == 3:
            year = int(parts[0])
            return f"{year - 1}-{str(year)[2:]}"
    return "Unknown"


def _build_config_from_form(form):
    """Build company config dict from form data."""
    config = {
        "cin": form.get("cin", "").strip().upper(),
        "name": form.get("name", "").strip(),
        "registered_address": {
            "line1": form.get("address_line1", "").strip(),
            "line2": form.get("address_line2", "").strip(),
            "city": form.get("address_city", "").strip(),
            "state": form.get("address_state", "").strip(),
            "pincode": form.get("address_pincode", "").strip(),
            "country": form.get("address_country", "India").strip(),
        },
        "incorporation_date": form.get("incorporation_date", ""),
        "company_type": form.get("company_type", "Private"),
        "category": form.get("category", "Company limited by Shares"),
        "sub_category": form.get("sub_category", "Non-govt company"),
        "class_of_company": form.get("class_of_company", "Private"),
        "roc": form.get("roc", "").strip(),
        "email": form.get("company_email", "").strip(),
        "phone": form.get("phone", "").strip(),
        "website": form.get("website", "").strip(),
        "reporting_period": {
            "cy_start": form.get("cy_start", ""),
            "cy_end": form.get("cy_end", ""),
            "py_start": form.get("py_start", ""),
            "py_end": form.get("py_end", ""),
            "ppy_end": form.get("ppy_end", ""),
        },
        "is_listed": form.get("is_listed") == "on",
        "is_sme": form.get("is_sme") == "on",
        "has_subsidiary": form.get("has_subsidiary") == "on",
    }

    config["share_capital"] = {
        "equity_shares": {
            "share_type": "Equity",
            "face_value": _to_float(form.get("eq_face_value", "10")),
            "authorized_shares": _to_int(form.get("eq_authorized_shares", "0")),
            "authorized_amount": _to_float(form.get("eq_authorized_amount", "0")),
            "issued_shares_cy": _to_int(form.get("eq_issued_shares_cy", "0")),
            "issued_shares_py": _to_int(form.get("eq_issued_shares_py", "0")),
            "subscribed_shares_cy": _to_int(form.get("eq_subscribed_shares_cy", "0")),
            "subscribed_shares_py": _to_int(form.get("eq_subscribed_shares_py", "0")),
            "paid_up_shares_cy": _to_int(form.get("eq_paid_up_shares_cy", "0")),
            "paid_up_shares_py": _to_int(form.get("eq_paid_up_shares_py", "0")),
        }
    }

    config["directors"] = _collect_dynamic_rows(form, "director", [
        "din", "name", "designation", "date_of_appointment", "category",
    ], booleans=["is_signing_director", "is_signing_board_report"])

    config["shareholders"] = _collect_dynamic_rows(form, "shareholder", [
        "name", "category",
    ], numbers={"shares_held_cy": int, "shares_held_py": int,
                "percentage_cy": float, "percentage_py": float})

    config["auditor"] = {
        "firm_name": form.get("auditor_firm_name", "").strip(),
        "firm_registration_number": form.get("auditor_frn", "").strip(),
        "auditor_name": form.get("auditor_name", "").strip(),
        "membership_number": form.get("auditor_membership", "").strip(),
        "address": form.get("auditor_address", "").strip(),
        "audit_report_date": form.get("audit_report_date", ""),
        "audit_qualification": form.get("audit_qualification", "Unqualified"),
    }

    return config


def _collect_dynamic_rows(form, prefix, text_fields, booleans=None, numbers=None):
    """Collect dynamic form rows like director_0_name, director_1_name, etc."""
    rows = []
    i = 0
    while True:
        key = f"{prefix}_{i}_name" if "name" in text_fields else f"{prefix}_{i}_{text_fields[0]}"
        if key not in form:
            break
        row = {}
        for field in text_fields:
            row[field] = form.get(f"{prefix}_{i}_{field}", "").strip()
        if booleans:
            for field in booleans:
                row[field] = form.get(f"{prefix}_{i}_{field}") == "on"
        if numbers:
            for field, typ in numbers.items():
                val = form.get(f"{prefix}_{i}_{field}", "0")
                try:
                    row[field] = typ(val) if val else 0
                except (ValueError, TypeError):
                    row[field] = 0
        rows.append(row)
        i += 1
    return rows


def _to_int(val):
    try:
        return int(val) if val else 0
    except (ValueError, TypeError):
        return 0


def _to_float(val):
    try:
        return float(val) if val else 0.0
    except (ValueError, TypeError):
        return 0.0

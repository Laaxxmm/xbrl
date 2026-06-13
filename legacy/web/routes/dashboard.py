from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from ..extensions import db
from ..models.company import Company
from ..models.filing import Filing

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@login_required
def index():
    companies = current_user.companies.order_by(Company.updated_at.desc()).all()
    recent_filings = (
        Filing.query
        .join(Company)
        .filter(Company.user_id == current_user.id)
        .order_by(Filing.updated_at.desc())
        .limit(10)
        .all()
    )
    return render_template("dashboard/index.html", companies=companies, filings=recent_filings)


@dashboard_bp.route("/companies")
@login_required
def companies():
    companies = current_user.companies.order_by(Company.updated_at.desc()).all()
    return render_template("dashboard/companies.html", companies=companies)


@dashboard_bp.route("/companies/<company_id>/delete", methods=["POST"])
@login_required
def delete_company(company_id):
    company = Company.query.filter_by(id=company_id, user_id=current_user.id).first_or_404()
    db.session.delete(company)
    db.session.commit()
    flash(f"Company '{company.name}' deleted.", "success")
    return redirect(url_for("dashboard.companies"))

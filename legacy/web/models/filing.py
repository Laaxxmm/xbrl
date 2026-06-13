import uuid
from datetime import datetime, timezone
from ..extensions import db


class Filing(db.Model):
    __tablename__ = "filings"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    company_id = db.Column(db.String(36), db.ForeignKey("companies.id"), nullable=False, index=True)
    financial_year = db.Column(db.String(10), nullable=False)
    status = db.Column(db.String(20), default="draft")
    excel_path = db.Column(db.String(500), nullable=True)
    docx_directors_path = db.Column(db.String(500), nullable=True)
    docx_auditors_path = db.Column(db.String(500), nullable=True)
    docx_policies_path = db.Column(db.String(500), nullable=True)
    output_xml_path = db.Column(db.String(500), nullable=True)
    validation_result = db.Column(db.Text, nullable=True)
    context_count = db.Column(db.Integer, default=0)
    fact_count = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

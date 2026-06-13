import uuid
from datetime import datetime, timezone
from ..extensions import db


class Company(db.Model):
    __tablename__ = "companies"

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.String(36), db.ForeignKey("users.id"), nullable=False, index=True)
    cin = db.Column(db.String(21), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    config_json = db.Column(db.Text, nullable=False, default="{}")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    filings = db.relationship("Filing", backref="company", lazy="dynamic",
                              cascade="all, delete-orphan")

    __table_args__ = (
        db.UniqueConstraint("user_id", "cin", name="uq_user_cin"),
    )

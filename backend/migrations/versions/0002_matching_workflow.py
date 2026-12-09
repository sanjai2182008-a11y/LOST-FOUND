"""Add duplicate, availability, fraud, and QR handover records.

Revision ID: 0002_matching_workflow
Revises: 0001_initial
"""
from alembic import op
from app.database import Base
from app import models  # noqa: F401

revision = "0002_matching_workflow"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    # create_all(checkfirst=True) creates only newly introduced tables and leaves
    # existing user/report/match records and their tables untouched.
    Base.metadata.create_all(bind=op.get_bind())


def downgrade():
    bind = op.get_bind()
    for table in ("handover_codes", "fraud_reports", "availability_confirmations", "duplicate_reports"):
        Base.metadata.tables[table].drop(bind=bind, checkfirst=True)

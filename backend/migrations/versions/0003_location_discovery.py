"""Add private report coordinates and map visibility.

Revision ID: 0003_location_discovery
Revises: 0002_matching_workflow
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0003_location_discovery"
down_revision = "0002_matching_workflow"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    existing = {column["name"] for column in inspect(bind).get_columns("items")}
    if "latitude" not in existing:
        op.add_column("items", sa.Column("latitude", sa.Float(), nullable=True))
    if "longitude" not in existing:
        op.add_column("items", sa.Column("longitude", sa.Float(), nullable=True))
    if "hide_location_on_map" not in existing:
        op.add_column("items", sa.Column("hide_location_on_map", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    bind = op.get_bind()
    existing = {column["name"] for column in inspect(bind).get_columns("items")}
    for name in ("hide_location_on_map", "longitude", "latitude"):
        if name in existing:
            op.drop_column("items", name)

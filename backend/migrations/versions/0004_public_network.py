"""Add permanent LOCATO IDs, report visibility, and notification priority.

Existing reports remain public, matching the shared-feed behavior they had
before this setting was introduced.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0004_public_network"
down_revision = "0003_location_discovery"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    users = {column["name"] for column in inspector.get_columns("users")}
    items = {column["name"] for column in inspector.get_columns("items")}
    notifications = {column["name"] for column in inspector.get_columns("notifications")}

    if "member_id" not in users:
        op.add_column("users", sa.Column("member_id", sa.String(length=20), nullable=True))
        rows = bind.execute(sa.text("SELECT id FROM users ORDER BY id")).all()
        for (user_id,) in rows:
            bind.execute(sa.text("UPDATE users SET member_id=:member_id WHERE id=:id"),
                         {"member_id": f"LOC-{user_id:08d}", "id": user_id})
        op.create_index("ix_users_member_id", "users", ["member_id"], unique=True)

    if "visibility" not in items:
        op.add_column("items", sa.Column("visibility", sa.String(length=12), nullable=False, server_default="public"))
        op.create_index("ix_items_visibility", "items", ["visibility"], unique=False)

    if "priority" not in notifications:
        op.add_column("notifications", sa.Column("priority", sa.String(length=12), nullable=False, server_default="normal"))
        op.create_index("ix_notifications_priority", "notifications", ["priority"], unique=False)


def downgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    for table, column, index in (
        ("notifications", "priority", "ix_notifications_priority"),
        ("items", "visibility", "ix_items_visibility"),
        ("users", "member_id", "ix_users_member_id"),
    ):
        columns = {col["name"] for col in inspect(bind).get_columns(table)}
        indexes = {idx["name"] for idx in inspect(bind).get_indexes(table)}
        if column in columns:
            if index in indexes:
                op.drop_index(index, table_name=table)
            op.drop_column(table, column)

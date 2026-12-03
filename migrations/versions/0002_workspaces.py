"""Workspaces: separate avatars, plays, runs and limits per person or client.

Existing avatars, plays and runs are moved into a workspace called "Default".

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""
from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

DEFAULT_ID = "defaultworkspace0000000000000000"


def upgrade() -> None:
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("contact_name", sa.String(length=200), nullable=False),
        sa.Column("contact_email", sa.String(length=255), nullable=False),
        sa.Column("contact_phone", sa.String(length=50), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("max_avatars", sa.Integer(), nullable=True),
        sa.Column("max_plays", sa.Integer(), nullable=True),
        sa.Column("monthly_minutes", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    for table in ("avatars", "plays", "runs"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("workspace_id", sa.String(length=32), nullable=True))

    conn = op.get_bind()
    existing = sum(conn.execute(sa.text(f"SELECT COUNT(*) FROM {t}")).scalar() or 0 for t in ("avatars", "plays", "runs"))
    if existing:
        now = datetime.now(timezone.utc)
        conn.execute(
            sa.text(
                "INSERT INTO workspaces (id, name, contact_name, contact_email, contact_phone, notes, active, "
                "created_at, updated_at) VALUES (:id, 'Default', '', '', '', '', :active, :now, :now)"
            ),
            {"id": DEFAULT_ID, "active": True, "now": now},
        )
        conn.execute(sa.text("UPDATE avatars SET workspace_id = :id"), {"id": DEFAULT_ID})
        conn.execute(sa.text("UPDATE plays SET workspace_id = :id"), {"id": DEFAULT_ID})
        conn.execute(sa.text(
            "UPDATE runs SET workspace_id = (SELECT plays.workspace_id FROM plays WHERE plays.id = runs.play_id)"
        ))

    for table, ondelete in (("avatars", "RESTRICT"), ("plays", "RESTRICT"), ("runs", "CASCADE")):
        with op.batch_alter_table(table) as batch:
            batch.alter_column("workspace_id", existing_type=sa.String(length=32), nullable=False)
            batch.create_index(batch.f(f"ix_{table}_workspace_id"), ["workspace_id"], unique=False)
            batch.create_foreign_key(f"fk_{table}_workspace_id", "workspaces", ["workspace_id"], ["id"],
                                     ondelete=ondelete)


def downgrade() -> None:
    for table in ("runs", "plays", "avatars"):
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"fk_{table}_workspace_id", type_="foreignkey")
            batch.drop_index(batch.f(f"ix_{table}_workspace_id"))
            batch.drop_column("workspace_id")
    op.drop_table("workspaces")

"""Welcome clip played while a play's voice call connects.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("plays") as batch:
        batch.add_column(sa.Column("intro_file", sa.String(80), server_default="", nullable=False))
        batch.add_column(sa.Column("intro_seconds", sa.Float(), server_default="0", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("plays") as batch:
        batch.drop_column("intro_seconds")
        batch.drop_column("intro_file")

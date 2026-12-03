"""Play scripts: script, FAQ and Dograh workflow link for each play.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "play_scripts",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("play_id", sa.String(length=32), nullable=False),
        sa.Column("persona_name", sa.String(length=200), nullable=False),
        sa.Column("greeting", sa.Text(), nullable=False),
        sa.Column("closing", sa.Text(), nullable=False),
        sa.Column("languages", sa.String(length=10), nullable=False),
        sa.Column("script_text", sa.Text(), nullable=False),
        sa.Column("faq_text", sa.Text(), nullable=False),
        sa.Column("kb_mode", sa.String(length=20), nullable=False),
        sa.Column("document_uuids", sa.Text(), nullable=False),
        sa.Column("dograh_workflow_id", sa.Integer(), nullable=True),
        sa.Column("dograh_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["play_id"], ["plays.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_play_scripts_play_id"), "play_scripts", ["play_id"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_play_scripts_play_id"), table_name="play_scripts")
    op.drop_table("play_scripts")

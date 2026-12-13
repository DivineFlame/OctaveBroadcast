"""Ads shown around the avatar on the talk page.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "play_ads",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("play_id", sa.String(length=32), nullable=False),
        sa.Column("side", sa.String(length=10), nullable=False),
        sa.Column("filename", sa.String(length=100), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("animated", sa.Boolean(), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("link_url", sa.String(length=500), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("clicks", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["play_id"], ["plays.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_play_ads_play_id"), "play_ads", ["play_id"], unique=False)
    with op.batch_alter_table("plays") as batch:
        batch.add_column(sa.Column("ad_rotate_seconds", sa.Integer(), server_default="8", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("plays") as batch:
        batch.drop_column("ad_rotate_seconds")
    op.drop_index(op.f("ix_play_ads_play_id"), table_name="play_ads")
    op.drop_table("play_ads")

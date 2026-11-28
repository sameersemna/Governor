"""Add durable price, account quota and paid-spend metadata.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_prices",
        sa.Column("model_id", sa.Text(), primary_key=True),
        sa.Column("input_usd_per_million", sa.Float(), nullable=False),
        sa.Column("output_usd_per_million", sa.Float(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("verified_at", sa.TIMESTAMP(timezone=True), nullable=False),
    )
    op.create_table(
        "account_quotas",
        sa.Column("provider", sa.Text(), primary_key=True),
        sa.Column("remaining", sa.Float(), nullable=False),
        sa.Column("limit", sa.Float(), nullable=False),
        sa.Column("reset_at", sa.Float(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("verified_at", sa.TIMESTAMP(timezone=True), nullable=False),
    )
    op.create_table(
        "paid_spend_usage",
        sa.Column("day", sa.Text(), primary_key=True),
        sa.Column("usd", sa.Float(), nullable=False),
    )
    op.create_table(
        "paid_spend_caps",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("daily_usd", sa.Float(), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=False),
        sa.Column("at", sa.TIMESTAMP(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("paid_spend_caps")
    op.drop_table("paid_spend_usage")
    op.drop_table("account_quotas")
    op.drop_table("model_prices")

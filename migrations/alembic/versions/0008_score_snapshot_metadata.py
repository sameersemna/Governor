"""Add sample counts and version metadata to score snapshots.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "score_snapshots",
        sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "score_snapshots",
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
    )
    op.add_column(
        "score_snapshots",
        sa.Column(
            "prior_version",
            sa.Text(),
            nullable=False,
            server_default="v1",
        ),
    )
    op.add_column(
        "score_snapshots",
        sa.Column(
            "policy_version",
            sa.Text(),
            nullable=False,
            server_default="v1",
        ),
    )
    op.alter_column("score_snapshots", "sample_count", server_default=None)
    op.alter_column("score_snapshots", "confidence", server_default=None)
    op.alter_column("score_snapshots", "prior_version", server_default=None)
    op.alter_column("score_snapshots", "policy_version", server_default=None)


def downgrade() -> None:
    op.drop_column("score_snapshots", "policy_version")
    op.drop_column("score_snapshots", "prior_version")
    op.drop_column("score_snapshots", "confidence")
    op.drop_column("score_snapshots", "sample_count")

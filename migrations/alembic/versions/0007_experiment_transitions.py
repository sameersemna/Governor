"""Add an audit log for canary/shadow/rollback transitions.

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "experiment_transitions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("from_percent", sa.Float(), nullable=False),
        sa.Column("to_percent", sa.Float(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=True),
        sa.Column(
            "at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "experiment_transitions_at_idx",
        "experiment_transitions",
        ["at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "experiment_transitions_at_idx",
        table_name="experiment_transitions",
    )
    op.drop_table("experiment_transitions")

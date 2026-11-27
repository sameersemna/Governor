"""Add model/profile/task context to route outcomes.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("route_outcomes", sa.Column("model_id", sa.Text(), nullable=True))
    op.add_column("route_outcomes", sa.Column("profile", sa.Text(), nullable=True))
    op.add_column("route_outcomes", sa.Column("task_type", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("route_outcomes", "task_type")
    op.drop_column("route_outcomes", "profile")
    op.drop_column("route_outcomes", "model_id")

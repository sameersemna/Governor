"""Add label source and privacy metadata to route outcomes.

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "route_outcomes",
        sa.Column("label_source", sa.Text(), nullable=False, server_default="unknown"),
    )
    op.add_column(
        "route_outcomes",
        sa.Column("privacy", sa.Text(), nullable=False, server_default="unknown"),
    )
    op.alter_column("route_outcomes", "label_source", server_default=None)
    op.alter_column("route_outcomes", "privacy", server_default=None)


def downgrade() -> None:
    op.drop_column("route_outcomes", "privacy")
    op.drop_column("route_outcomes", "label_source")

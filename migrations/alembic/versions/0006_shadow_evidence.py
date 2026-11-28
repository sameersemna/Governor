"""Add durable side-effect-free shadow candidate evidence.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shadow_evidence",
        sa.Column("route_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("live_model_id", sa.Text(), nullable=False),
        sa.Column("candidate_model_id", sa.Text(), nullable=False),
        sa.Column("profile", sa.Text(), nullable=False),
        sa.Column("task_type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("result_sha256", sa.Text(), nullable=False),
        sa.Column(
            "at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("route_id"),
    )
    op.create_index("shadow_evidence_at_idx", "shadow_evidence", ["at"], unique=False)


def downgrade() -> None:
    op.drop_index("shadow_evidence_at_idx", table_name="shadow_evidence")
    op.drop_table("shadow_evidence")

"""feedback table (thumbs up/down on AI answers) and trace_id on plans and insight_executions

Hand-written to match app/models/feedback.py, plan.py and execution.py. Only additions: a new table and two
nullable columns, so the running app (which does not know them yet) keeps working while this is applied.

Revision ID: d4f8a2c61e57
Revises: c7e2f4a91b08
Create Date: 2026-12-10 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'd4f8a2c61e57'
down_revision: Union[str, Sequence[str], None] = 'c7e2f4a91b08'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("target_type", sa.String(length=20), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("rating", sa.SmallInteger(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "target_type", "target_id", name="uq_feedback_user_target"),
        sa.CheckConstraint("rating IN (1, -1)", name="ck_feedback_rating"),
        sa.CheckConstraint("target_type IN ('plan', 'insight')", name="ck_feedback_target_type"),
    )
    op.create_index("ix_feedback_user_id", "feedback", ["user_id"])
    op.add_column("plans", sa.Column("trace_id", sa.String(length=32), nullable=True))
    op.add_column("insight_executions", sa.Column("trace_id", sa.String(length=32), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("insight_executions", "trace_id")
    op.drop_column("plans", "trace_id")
    op.drop_index("ix_feedback_user_id", table_name="feedback")
    op.drop_table("feedback")

"""add expense amount check constraint

The Expense model declared CheckConstraint("amount > 0", name="check_amount_positive"), but a
duplicated __table_args__ silently dropped it, and no earlier migration ever created it. The
API already rejects amount <= 0 (Pydantic Field(gt=0)); this makes the database enforce it too.

BEFORE running `alembic upgrade head`, make sure no bad rows exist, otherwise Postgres refuses
to add the constraint:

    SELECT id, user_id, amount FROM expenses WHERE amount <= 0;

Revision ID: e3b7a1c94d20
Revises: 639c88a0d535
Create Date: 2026-11-27 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'e3b7a1c94d20'
down_revision: Union[str, Sequence[str], None] = '639c88a0d535'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_check_constraint(
        "check_amount_positive",
        "expenses",
        "amount > 0",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("check_amount_positive", "expenses", type_="check")

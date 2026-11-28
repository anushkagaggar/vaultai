"""Guards against the old bug where a duplicated __table_args__ dropped the CHECK constraint."""

from sqlalchemy import CheckConstraint

from app.models.expense import Expense


def test_expense_table_keeps_check_constraint():
    checks = {
        c.name: str(c.sqltext)
        for c in Expense.__table__.constraints
        if isinstance(c, CheckConstraint)
    }

    assert "check_amount_positive" in checks
    assert "amount > 0" in checks["check_amount_positive"]


def test_expense_table_keeps_user_date_index():
    index_names = {i.name for i in Expense.__table__.indexes}

    assert "idx_expenses_user_date" in index_names

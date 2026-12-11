"""Creating, changing and deleting a user's expenses: the one implementation (V9).

Used by routes/expenses.py (the web app) and by the MCP write tools (app/mcp/server.py), so both follow the
same rules: categories stored lower-cased, the V8 category-feedback row when the user overrode a suggestion,
and every lookup filtered by the caller's user id (another user's expense is simply "not found").
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import func

from app.core.categories import category_key, is_known_category, normalize_category
from app.models.bill import CategoryFeedback
from app.models.expense import Expense
from app.schemas.expense import ExpenseCreate, ExpenseUpdate


class ExpenseNotFound(Exception):
    """No expense with that id belongs to this user."""


def as_dict(expense: Expense) -> dict[str, Any]:
    return {
        "id": expense.id,
        "amount": expense.amount,
        "category": expense.category,
        "description": expense.description,
        "expense_date": expense.expense_date.isoformat() if expense.expense_date else None,
        "extra_data": expense.extra_data,
    }


async def _owned(db: AsyncSession, user_id: int, expense_id: int) -> Expense:
    expense = (await db.execute(
        select(Expense).where(Expense.id == expense_id, Expense.user_id == user_id)
    )).scalar_one_or_none()
    if expense is None:
        raise ExpenseNotFound(f"Expense {expense_id} not found")
    return expense


async def create(db: AsyncSession, *, user_id: int, data: ExpenseCreate, feedback_source: str = "form") -> Expense:
    expense = Expense(
        user_id=user_id,
        amount=data.amount,
        category=data.category.lower() if data.category else None,
        description=data.description,
        expense_date=data.expense_date or date.today(),
        extra_data=data.extra_data,
    )
    db.add(expense)

    # V8: the user changed the suggested category -> a training row for the next fine-tune (same rule as bill confirm).
    predicted = data.predicted_category
    if (data.description and predicted and is_known_category(predicted)
            and category_key(predicted) != category_key(data.category)):
        db.add(CategoryFeedback(
            user_id=user_id,
            text=data.description[:255],
            predicted=normalize_category(predicted),
            final=data.category,
            source=feedback_source,
        ))

    await db.commit()
    await db.refresh(expense)
    return expense


async def update(db: AsyncSession, *, user_id: int, expense_id: int, data: ExpenseUpdate,
                 keep_extra_data: bool = False) -> Expense:
    """Change only the fields that were sent. keep_extra_data=True ignores extra_data (MCP may not change it)."""
    expense = await _owned(db, user_id, expense_id)
    changes = data.model_dump(exclude_unset=True)
    if keep_extra_data:
        changes.pop("extra_data", None)
    if changes.get("category"):
        changes["category"] = changes["category"].lower()
    for key, value in changes.items():
        setattr(expense, key, value)
    expense.updated_at = func.now()
    await db.commit()
    await db.refresh(expense)
    return expense


async def delete(db: AsyncSession, *, user_id: int, expense_id: int) -> Optional[dict[str, Any]]:
    """Delete one of the user's expenses. Returns what was deleted."""
    expense = await _owned(db, user_id, expense_id)
    gone = as_dict(expense)
    await db.delete(expense)
    await db.commit()
    return gone

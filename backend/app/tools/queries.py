"""The SQL layer: every query the data tools run. Only SELECTs live here.

Rules every function follows
- The first condition is always `user_id = :user_id`. The id comes from the logged-in user
  (JWT middleware), never from the LLM; `require_user` refuses anything that is not a real id.
- Queries are fixed SQLAlchemy statements with bound parameters. No SQL text is ever built from
  user or model input, so nothing the LLM writes can change a query's shape.
- Columns are listed explicitly (no SELECT *), and every list query has a LIMIT.
- Categories are compared lower-cased, the form the API stores them in (app.core.categories).

The functions take an AsyncSession or an AsyncConnection. The tools call them through
`registry.read_only_connection` (a read-only transaction with a statement timeout); the existing
routes and analytics call them with their normal session, so each sum is written once.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional, Union

from sqlalchemy import and_, extract, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.categories import category_key
from app.models.bill import STALE_AFTER, BillUpload
from app.models.expense import Expense
from app.models.plan import Plan

Executor = Union[AsyncSession, AsyncConnection]

MERCHANT = Expense.extra_data["merchant"].as_string()       # set on expenses created from a bill
CATEGORY_KEY = func.lower(Expense.category)
_LIKE_ESCAPE = "/"


def require_user(user_id: object) -> int:
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("a logged-in user id is required")
    return user_id


def like_pattern(text: str) -> str:
    """'%text%' for a case-insensitive LIKE, with the user's own % and _ matched literally."""
    escaped = (
        text.lower()
        .replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"


def expense_scope(
    user_id: int,
    start: Optional[date] = None,
    end: Optional[date] = None,
    category: Optional[str] = None,
    text: Optional[str] = None,
) -> list:
    """WHERE conditions for one user's expenses. user_id is always the first condition."""
    conditions = [Expense.user_id == require_user(user_id)]
    if start is not None:
        conditions.append(Expense.expense_date >= start)
    if end is not None:
        conditions.append(Expense.expense_date <= end)
    if category:
        conditions.append(CATEGORY_KEY == category_key(category))
    if text:
        pattern = like_pattern(text)
        conditions.append(or_(
            func.lower(Expense.description).like(pattern, escape=_LIKE_ESCAPE),
            func.lower(MERCHANT).like(pattern, escape=_LIKE_ESCAPE),
        ))
    return conditions


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------

async def spend_sum(
    db: Executor,
    user_id: int,
    start: Optional[date] = None,
    end: Optional[date] = None,
    category: Optional[str] = None,
    text: Optional[str] = None,
) -> tuple[float, int]:
    """(total, number of expenses).

    SELECT COALESCE(SUM(amount), 0), COUNT(id) FROM expenses
    WHERE user_id = :user_id [AND expense_date BETWEEN ..] [AND lower(category) = ..] [AND text LIKE ..]
    """
    stmt = select(
        func.coalesce(func.sum(Expense.amount), 0.0),
        func.count(Expense.id),
    ).where(*expense_scope(user_id, start, end, category, text))
    total, count = (await db.execute(stmt)).one()
    return float(total or 0), int(count or 0)


async def category_totals(
    db: Executor,
    user_id: int,
    start: Optional[date] = None,
    end: Optional[date] = None,
) -> list[tuple[str, float]]:
    """[(category key, total)], largest first.

    SELECT lower(category) AS cat, SUM(amount) AS total FROM expenses
    WHERE user_id = :user_id [AND expense_date BETWEEN ..]
    GROUP BY lower(category) ORDER BY total DESC, cat
    """
    key = CATEGORY_KEY.label("cat")
    total = func.sum(Expense.amount).label("total")
    stmt = (
        select(key, total)
        .where(*expense_scope(user_id, start, end))
        .group_by(CATEGORY_KEY)
        .order_by(total.desc(), key)
    )
    return [(row.cat, float(row.total or 0)) for row in (await db.execute(stmt)).all()]


async def expense_rows(
    db: Executor,
    user_id: int,
    *,
    start: Optional[date],
    end: Optional[date],
    order: Literal["newest", "largest"],
    limit: int,
    category: Optional[str] = None,
    text: Optional[str] = None,
) -> list[dict]:
    """Single expenses, newest first or largest first.

    SELECT id, expense_date, amount, category, description, extra_data->>'merchant'
    FROM expenses WHERE user_id = :user_id [AND ..] ORDER BY .. LIMIT :limit
    """
    if order == "largest":
        ordering = (Expense.amount.desc(), Expense.expense_date.desc(), Expense.id.desc())
    else:
        ordering = (Expense.expense_date.desc(), Expense.id.desc())
    stmt = (
        select(
            Expense.id,
            Expense.expense_date,
            Expense.amount,
            Expense.category,
            Expense.description,
            MERCHANT.label("merchant"),
        )
        .where(*expense_scope(user_id, start, end, category, text))
        .order_by(*ordering)
        .limit(max(1, int(limit)))
    )
    return [dict(row._mapping) for row in (await db.execute(stmt)).all()]


async def month_totals(
    db: Executor,
    user_id: int,
    start: date,
    end: date,
    category: Optional[str] = None,
) -> dict[tuple[int, int], float]:
    """{(year, month): total}; months with no expenses are absent.

    SELECT EXTRACT(year ..) AS y, EXTRACT(month ..) AS m, SUM(amount) FROM expenses
    WHERE user_id = :user_id AND expense_date BETWEEN :start AND :end [AND lower(category) = ..]
    GROUP BY y, m
    """
    year = extract("year", Expense.expense_date)
    month = extract("month", Expense.expense_date)
    stmt = (
        select(year.label("y"), month.label("m"), func.sum(Expense.amount).label("total"))
        .where(*expense_scope(user_id, start, end, category))
        .group_by(year, month)
    )
    return {
        (int(row.y), int(row.m)): float(row.total or 0)
        for row in (await db.execute(stmt)).all()
    }


async def first_expense_date(
    db: Executor,
    user_id: int,
    category: Optional[str] = None,
) -> Optional[date]:
    """SELECT MIN(expense_date) FROM expenses WHERE user_id = :user_id [AND lower(category) = ..]"""
    stmt = select(func.min(Expense.expense_date)).where(*expense_scope(user_id, category=category))
    value = (await db.execute(stmt)).scalar()
    if isinstance(value, str):                      # SQLite (tests) returns MIN() of a date as text
        value = date.fromisoformat(value)
    return value


# ---------------------------------------------------------------------------
# Plans and bills
# ---------------------------------------------------------------------------

async def latest_plan_row(
    db: Executor,
    user_id: int,
    plan_type: Optional[str] = None,
) -> Optional[dict]:
    """SELECT id, plan_type, created_at, status, degraded, projected_outcomes, explanation
    FROM plans WHERE user_id = :user_id [AND plan_type = ..] ORDER BY id DESC LIMIT 1
    """
    conditions = [Plan.user_id == require_user(user_id)]
    if plan_type:
        conditions.append(Plan.plan_type == plan_type)
    stmt = (
        select(
            Plan.id,
            Plan.plan_type,
            Plan.created_at,
            Plan.status,
            Plan.degraded,
            Plan.projected_outcomes,
            Plan.explanation,
        )
        .where(*conditions)
        .order_by(Plan.id.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).first()
    return dict(row._mapping) if row else None


async def recent_bills(
    db: Executor,
    user_id: int,
    *,
    status: Optional[str],
    limit: int,
    now: datetime,
) -> list[dict]:
    """Newest bill uploads. A bill stuck in 'processing' past STALE_AFTER counts as 'failed'
    (the same rule as models.bill.is_stale), so filtering by status agrees with what is reported.

    SELECT id, created_at, updated_at, original_filename, status, error FROM bill_uploads
    WHERE user_id = :user_id [AND status ..] ORDER BY created_at DESC, id DESC LIMIT :limit
    """
    conditions = [BillUpload.user_id == require_user(user_id)]
    started = func.coalesce(BillUpload.updated_at, BillUpload.created_at)
    cutoff = now - STALE_AFTER
    if status == "failed":
        conditions.append(or_(
            BillUpload.status == "failed",
            and_(BillUpload.status == "processing", started < cutoff),
        ))
    elif status == "processing":
        conditions.append(and_(
            BillUpload.status == "processing",
            or_(started.is_(None), started >= cutoff),
        ))
    elif status:
        conditions.append(BillUpload.status == status)
    stmt = (
        select(
            BillUpload.id,
            BillUpload.created_at,
            BillUpload.updated_at,
            BillUpload.original_filename,
            BillUpload.status,
            BillUpload.error,
        )
        .where(*conditions)
        .order_by(BillUpload.created_at.desc(), BillUpload.id.desc())
        .limit(max(1, int(limit)))
    )
    return [dict(row._mapping) for row in (await db.execute(stmt)).all()]

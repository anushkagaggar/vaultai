"""V2 deterministic analytics, used by the plan agents, insights and /plans.

The sums come from app/tools/queries.py and the trend thresholds from app/tools/spending.py, so
the dashboard, the plans and the "Ask your data" tools all count spending the same way.
The shape of build_trends_report() is unchanged (the plan agents validate it).
"""
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.expense import Expense
from app.tools import queries
from app.tools.spending import classify_change


# ----------------------------
# Rolling Averages
# ----------------------------

async def rolling_averages(
    db: AsyncSession,
    user_id: int,
    today: Optional[date] = None,
):
    """Average amount PER EXPENSE over the last 30/60/90 days.

    Note: this is not the average per day (the average_spend tool computes that). The plan
    agents were built on this number, so it is kept as it is.
    """
    today = today or date.today()
    windows = [30, 60, 90]
    result = {}

    for days in windows:
        start = today - timedelta(days=days)

        stmt = (
            select(func.avg(Expense.amount))
            .where(
                Expense.user_id == user_id,
                Expense.expense_date >= start,
                Expense.expense_date <= today
            )
        )

        res = await db.execute(stmt)

        avg_val = res.scalar()

        result[f"{days}_day_avg"] = round(avg_val or 0, 2)

    return result


# ----------------------------
# Month Comparison
# ----------------------------

async def monthly_comparison(
    db: AsyncSession,
    user_id: int,
    today: Optional[date] = None,
):
    today = today or date.today()
    current_start = today.replace(day=1)
    prev_end = current_start - timedelta(days=1)
    prev_start = prev_end.replace(day=1)

    current_total, _ = await queries.spend_sum(db, user_id, current_start, today)
    prev_total, _ = await queries.spend_sum(db, user_id, prev_start, prev_end)

    pct = None
    if prev_total > 0:
        pct = round(((current_total - prev_total) / prev_total) * 100, 2)

    return {
        "current_month": round(current_total, 2),
        "previous_month": round(prev_total, 2),
        "percent_change": pct
    }


# ----------------------------
# Category Totals
# ----------------------------

async def top_categories(
    db: AsyncSession,
    user_id: int,
    limit: int = 5
):
    """All-time totals per category (lower-cased key), largest first."""
    rows = await queries.category_totals(db, user_id)
    return [
        {"category": key, "total": round(total, 2)}
        for key, total in rows[:limit]
    ]


# ----------------------------
# Trend Classification
# ----------------------------

def classify_trend(monthly_data: dict):
    return classify_change(monthly_data.get("percent_change"))


# ----------------------------
# Main Generator
# ----------------------------

async def build_trends_report(db: AsyncSession, user_id: int):

    monthly = await monthly_comparison(db, user_id)

    return {
        "rolling": await rolling_averages(db, user_id),
        "monthly": monthly,
        "trend_type": classify_trend(monthly),
        "categories": await top_categories(db, user_id)
    }

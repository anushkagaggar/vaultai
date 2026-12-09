"""Spending tools: the logic on top of queries.py. All arithmetic happens here, never in the LLM.

Each tool is `async def tool(db, user_id, args, ctx) -> dict`, where `args` has already been
checked by args.validate_args and `ctx` carries today's date. Results are plain JSON-ready dicts;
every number the model may quote is in them, already rounded.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from app.core.categories import normalize_category
from app.tools import queries as q
from app.tools.args import BadArgs
from app.tools.context import Context
from app.tools.periods import Period, month_starts, resolve_period

DAYS_PER_MONTH = 365.25 / 12
DESCRIPTION_CHARS = 120


def money(value: float) -> float:
    return round(float(value or 0), 2)


def percent_change(new: float, old: float) -> Optional[float]:
    """(new - old) / old as a percentage; None when there is nothing to compare against."""
    if not old:
        return None
    return round((new - old) / old * 100, 1)


def display_category(key: Optional[str]) -> str:
    """'food' -> 'Food'. A free-text category a user typed is shown title-cased."""
    raw = (key or "").strip()
    return normalize_category(raw, default=raw.title() or "Other")


def classify_change(pct: Optional[float]) -> str:
    """Trend label for a percentage change. Moved here from analytics/trends.py classify_trend
    (which now calls this), so both use the same thresholds."""
    if pct is None:
        return "insufficient_data"
    if abs(pct) < 5:
        return "stable"
    if 5 <= pct < 50:
        return "moderate_increase"
    if pct >= 50:
        return "spike"
    if pct <= -20:
        return "drop"
    return "volatile"


def _expense_out(row: dict) -> dict:
    description = (row.get("description") or "").strip()
    return {
        "id": row["id"],
        "date": row["expense_date"].isoformat(),
        "amount": money(row["amount"]),
        "category": display_category(row["category"]),
        "description": description[:DESCRIPTION_CHARS],
        "merchant": row.get("merchant"),
    }


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

async def spend_total(db, user_id: int, args: dict, ctx: Context) -> dict:
    period = resolve_period(args["period"], ctx.today)
    total, count = await q.spend_sum(db, user_id, period.start, period.end, args["category"], args["text"])
    return {
        **period.as_dict(),
        "category": args["category"],
        "text": args["text"],
        "total": money(total),
        "count": count,
    }


async def spend_by_category(db, user_id: int, args: dict, ctx: Context) -> dict:
    period = resolve_period(args["period"], ctx.today)
    rows = await q.category_totals(db, user_id, period.start, period.end)
    grand = sum(total for _, total in rows)
    shown = rows[: args["limit"]]
    return {
        **period.as_dict(),
        "total": money(grand),
        "categories": [
            {
                "category": display_category(key),
                "total": money(total),
                "share_pct": round(total / grand * 100, 1) if grand else 0.0,
            }
            for key, total in shown
        ],
        "categories_not_shown": len(rows) - len(shown),
    }


def _length_note(a: Period, b: Period) -> Optional[str]:
    da, db_ = a.days(), b.days()
    if da is None or db_ is None or da == db_:
        return None
    return f"the periods have different lengths ({da} days vs {db_} days)"


async def compare_periods(db, user_id: int, args: dict, ctx: Context) -> dict:
    if args["category"] and args["by_category"]:
        raise BadArgs("compare_periods: give category or by_category, not both")
    a = resolve_period(args["period_a"], ctx.today)
    b = resolve_period(args["period_b"], ctx.today)

    out: dict = {"category": args["category"]}
    if args["by_category"]:
        totals_a = dict(await q.category_totals(db, user_id, a.start, a.end))
        totals_b = dict(await q.category_totals(db, user_id, b.start, b.end))
        total_a, total_b = sum(totals_a.values()), sum(totals_b.values())
        rows = [
            {
                "category": display_category(key),
                "a_total": money(totals_a.get(key, 0)),
                "b_total": money(totals_b.get(key, 0)),
                "difference": money(totals_a.get(key, 0) - totals_b.get(key, 0)),
                "percent_change": percent_change(totals_a.get(key, 0), totals_b.get(key, 0)),
            }
            for key in set(totals_a) | set(totals_b)
        ]
        rows.sort(key=lambda r: (-r["difference"], r["category"]))
        out["by_category"] = rows
    else:
        total_a, _ = await q.spend_sum(db, user_id, a.start, a.end, args["category"])
        total_b, _ = await q.spend_sum(db, user_id, b.start, b.end, args["category"])

    out.update({
        "a": {**a.as_dict(), "total": money(total_a), "days": a.days()},
        "b": {**b.as_dict(), "total": money(total_b), "days": b.days()},
        "difference": money(total_a - total_b),
        "percent_change": percent_change(total_a, total_b),
        "note": _length_note(a, b),
    })
    return out


async def largest_expenses(db, user_id: int, args: dict, ctx: Context) -> dict:
    period = resolve_period(args["period"], ctx.today)
    rows = await q.expense_rows(
        db, user_id, start=period.start, end=period.end, order="largest",
        limit=args["limit"], category=args["category"],
    )
    return {**period.as_dict(), "category": args["category"], "expenses": [_expense_out(r) for r in rows]}


async def find_expenses(db, user_id: int, args: dict, ctx: Context) -> dict:
    period = resolve_period(args["period"], ctx.today)
    limit = args["limit"]
    rows = await q.expense_rows(
        db, user_id, start=period.start, end=period.end, order="newest",
        limit=limit + 1, category=args["category"], text=args["text"],
    )
    return {
        **period.as_dict(),
        "category": args["category"],
        "text": args["text"],
        "expenses": [_expense_out(r) for r in rows[:limit]],
        "truncated": len(rows) > limit,
    }


def trend_label(totals: list[float]) -> tuple[str, Optional[float]]:
    """Label for a series of FULL months, oldest first: the last month against the average of the
    months before it. Fewer than 2 months, or nothing spent before, gives insufficient_data."""
    if len(totals) < 2:
        return "insufficient_data", None
    before = totals[:-1]
    baseline = sum(before) / len(before)
    pct = percent_change(totals[-1], baseline)
    return classify_change(pct), pct


async def monthly_trend(db, user_id: int, args: dict, ctx: Context) -> dict:
    starts = month_starts(args["months"], ctx.today)
    totals = await q.month_totals(db, user_id, starts[0], ctx.today, args["category"])
    rows = [
        {
            "month": f"{start:%Y-%m}",
            "total": money(totals.get((start.year, start.month), 0)),
            "partial": start.year == ctx.today.year and start.month == ctx.today.month,
        }
        for start in starts
    ]
    full = [r["total"] for r in rows if not r["partial"]]
    label, pct = trend_label(full)
    return {
        "category": args["category"],
        "from": starts[0].isoformat(),
        "to": ctx.today.isoformat(),
        "months": rows,
        "trend": label,
        "trend_change_pct": pct,
        "trend_basis": "last full month against the average of the full months before it; "
                       "the current month is partial and not used",
    }


async def average_spend(db, user_id: int, args: dict, ctx: Context) -> dict:
    period = resolve_period(args["period"], ctx.today)
    per = args["per"]
    start: Optional[date] = period.start
    if start is None:                               # all_time: from the first expense
        start = await q.first_expense_date(db, user_id, args["category"])
    out = {**period.as_dict(), "category": args["category"], "per": per}
    if start is None:
        return {**out, "average": 0.0, "total": 0.0, "days": 0, "units": 0.0, "note": "no expenses yet"}

    total, _ = await q.spend_sum(db, user_id, start, period.end, args["category"])
    days = (period.end - start).days + 1
    units = {"day": days, "week": days / 7, "month": days / DAYS_PER_MONTH}[per]
    note = None
    if units < 1:
        note = f"the period is shorter than one {per}, so the average is the total so far"
    return {
        **out,
        "from": start.isoformat(),
        "average": money(total / max(units, 1)),
        "total": money(total),
        "days": days,
        "units": round(units, 2),
        "note": note,
    }

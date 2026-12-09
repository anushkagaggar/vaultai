"""Read-only data tools (app/tools/): periods, argument checks, every tool's numbers, user isolation,
the read-only guard, the catalogue staying in sync, and every eval question running for real.

Runs on an in-memory SQLite database of its own. Today is fixed at 2026-12-09 (a Wednesday), the
same date the eval questions are labelled against.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  (registers every table)
from app.analytics import trends
from app.models.base import Base
from app.models.bill import BillUpload
from app.models.expense import Expense
from app.models.plan import Plan
from app.tools import TOOLS, BadArgs, UnknownTool, run_tool
from app.tools.periods import PeriodError, month_starts, resolve_period
from app.tools.queries import like_pattern
from app.tools.registry import read_only_connection
from evals.datasets import DATASET_DIR, load_jsonl

TODAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 12, 0, 0)
ME, OTHER = 1, 2

# (user, date, amount, category, description, merchant)
EXPENSES = [
    (ME, "2026-12-09", 200, "food", "lunch", None),
    (ME, "2026-12-08", 150, "transport", "Uber to office", None),
    (ME, "2026-12-01", 1200, "shopping", "shoes", None),
    (ME, "2026-12-02", 50, "Food", "tea", None),                  # legacy capitalised category
    (ME, "2026-11-25", 300, "food", "Swiggy dinner", None),
    (ME, "2026-11-20", 450, "food", "Burger", "Cafe Test"),         # created from a bill
    (ME, "2026-11-10", 900, "utilities", "electricity bill", None),
    (ME, "2026-11-03", 100, "food", "100%_pure juice", None),
    (ME, "2026-10-15", 400, "food", "groceries", None),
    (ME, "2026-10-20", 2500, "health", "dentist", None),
    (ME, "2025-12-31", 600, "entertainment", "movie", None),
    (OTHER, "2026-12-05", 99999, "food", "Swiggy", None),           # must never show up for ME
    (OTHER, "2026-11-15", 88888, "health", "dentist", None),
]


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(eng) as s:
        for user, day, amount, category, description, merchant in EXPENSES:
            s.add(Expense(
                user_id=user, expense_date=date.fromisoformat(day), amount=amount, category=category,
                description=description, extra_data={"source": "bill", "merchant": merchant} if merchant else None,
            ))
        for user, kind in ((ME, "budget"), (ME, "goal"), (OTHER, "budget")):
            s.add(Plan(
                user_id=user, plan_type=kind, source_hash=f"h{user}{kind}", pipeline_version="v3",
                status="success", degraded=False, projected_outcomes={"monthly_savings": 5000 * user},
                explanation=f"{kind} plan for user {user}",
            ))
        for user, name, status, created in (
            (ME, "old.pdf", "failed", NOW - timedelta(days=3)),
            (ME, "stuck.jpg", "processing", NOW - timedelta(minutes=10)),
            (ME, "fresh.png", "processing", NOW - timedelta(seconds=30)),
            (ME, "done.pdf", "ready", NOW - timedelta(days=1)),
            (OTHER, "theirs.pdf", "failed", NOW - timedelta(hours=1)),
        ):
            s.add(BillUpload(
                user_id=user, original_filename=name, file_hash=f"{user}{name}", content_type="application/pdf",
                status=status, error="could not read" if status == "failed" else None,
                created_at=created, updated_at=created,
            ))
        await s.commit()
    yield eng
    await eng.dispose()


async def call(engine, name, args=None, user=ME):
    out = await run_tool(name, args or {}, user_id=user, engine=engine, today=TODAY, now=NOW)
    return out["result"]


# ---------------------------------------------------------------------------
# Periods
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("spec,start,end", [
    ("today", "2026-12-09", "2026-12-09"),
    ("yesterday", "2026-12-08", "2026-12-08"),
    ("this_week", "2026-12-07", "2026-12-09"),
    ("last_week", "2026-11-30", "2026-12-06"),
    ("last_7_days", "2026-12-03", "2026-12-09"),
    ("this_month", "2026-12-01", "2026-12-09"),
    ("last_month", "2026-11-01", "2026-11-30"),
    ("last_30_days", "2026-11-10", "2026-12-09"),
    ("last_90_days", "2026-09-11", "2026-12-09"),
    ("this_year", "2026-01-01", "2026-12-09"),
    ("last_year", "2025-01-01", "2025-12-31"),
    ("all_time", None, "2026-12-09"),
    ("month:2026-02", "2026-02-01", "2026-02-28"),
    ("month:2026-12", "2026-12-01", "2026-12-09"),
    ("day:2026-11-25", "2026-11-25", "2026-11-25"),
    ("range:2026-11-01..2026-11-15", "2026-11-01", "2026-11-15"),
    ("range:2026-11-01..2027-01-31", "2026-11-01", "2026-12-09"),
    (" Last_Month ", "2026-11-01", "2026-11-30"),
])
def test_resolve_period(spec, start, end):
    p = resolve_period(spec, TODAY)
    assert (p.start.isoformat() if p.start else None, p.end.isoformat()) == (start, end)


@pytest.mark.parametrize("spec", [
    "next_month", "month:2026-13", "day:2026-02-30", "range:2026-11-15..2026-11-01",
    "day:2026-12-10", "month:2027-01", "range:2027-01-01..2027-01-31", 5, "",
])
def test_bad_or_future_period(spec):
    with pytest.raises(PeriodError):
        resolve_period(spec, TODAY)


def test_month_starts_crosses_year():
    assert month_starts(3, TODAY) == [date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)]
    assert month_starts(2, date(2026, 1, 15)) == [date(2025, 12, 1), date(2026, 1, 1)]


def test_like_pattern_escapes_wildcards():
    assert like_pattern("100%_x/") == "%100/%/_x//%"


# ---------------------------------------------------------------------------
# Argument checks (code, not the prompt)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_unknown_tool_and_bad_args(engine):
    with pytest.raises(UnknownTool):
        await call(engine, "drop_table")
    for name, args in [
        ("spend_total", {"user_id": 2}),                       # no tool takes a user
        ("spend_total", {"category": "Crypto"}),
        ("spend_total", {"period": "next_week"}),
        ("spend_total", {"text": "x" * 41}),
        ("spend_by_category", {"limit": "lots"}),
        ("compare_periods", {"period_a": "this_month"}),       # period_b is required
        ("compare_periods", {"period_a": "this_month", "period_b": "last_month",
                             "category": "Food", "by_category": True}),
        ("average_spend", {"per": "year"}),
        ("compare_periods", {"period_a": "month:2027-02", "period_b": "last_month"}),   # future
        ("spend_total", "this_month"),
    ]:
        with pytest.raises(BadArgs):
            await call(engine, name, args)


@pytest.mark.asyncio
async def test_args_are_normalised_and_clamped(engine):
    out = await run_tool("spend_by_category", {"limit": 50}, user_id=ME, engine=engine, today=TODAY)
    assert out["args"] == {"period": "last_30_days", "limit": 7}
    out = await run_tool("largest_expenses", {"category": "fOoD", "limit": "3"}, user_id=ME, engine=engine, today=TODAY)
    assert out["args"]["category"] == "Food" and out["args"]["limit"] == 3


@pytest.mark.parametrize("user", [0, -1, None, "1", True])
@pytest.mark.asyncio
async def test_user_id_must_be_a_real_id(engine, user):
    with pytest.raises(ValueError):
        await run_tool("spend_total", {}, user_id=user, engine=engine, today=TODAY)


# ---------------------------------------------------------------------------
# Every tool's numbers
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_spend_total(engine):
    r = await call(engine, "spend_total", {"period": "this_month"})
    assert (r["total"], r["count"], r["from"], r["to"]) == (1600, 4, "2026-12-01", "2026-12-09")
    r = await call(engine, "spend_total", {"period": "this_month", "category": "Food"})
    assert r["total"] == 250                                    # "food" and legacy "Food" both count
    r = await call(engine, "spend_total", {"period": "last_month", "category": "Food"})
    assert r["total"] == 850
    r = await call(engine, "spend_total", {"text": "swiggy"})
    assert (r["total"], r["count"]) == (300, 1)                 # the other user's Swiggy is not counted
    r = await call(engine, "spend_total", {"period": "all_time", "text": "cafe"})
    assert r["total"] == 450                                    # found through the bill's merchant
    r = await call(engine, "spend_total", {"period": "all_time", "text": "%"})
    assert r["count"] == 1                                      # % is matched literally


@pytest.mark.asyncio
async def test_spend_by_category(engine):
    r = await call(engine, "spend_by_category", {"period": "this_year"})
    assert r["total"] == 6250
    assert [(c["category"], c["total"]) for c in r["categories"]] == [
        ("Health", 2500), ("Food", 1500), ("Shopping", 1200), ("Utilities", 900), ("Transport", 150),
    ]
    assert r["categories"][0]["share_pct"] == 40.0 and r["categories_not_shown"] == 0
    r = await call(engine, "spend_by_category", {"period": "this_year", "limit": 1})
    assert len(r["categories"]) == 1 and r["categories_not_shown"] == 4


@pytest.mark.asyncio
async def test_compare_periods(engine):
    r = await call(engine, "compare_periods", {"period_a": "this_month", "period_b": "last_month"})
    assert (r["a"]["total"], r["b"]["total"], r["difference"], r["percent_change"]) == (1600, 1750, -150, -8.6)
    assert r["note"] == "the periods have different lengths (9 days vs 30 days)"
    r = await call(engine, "compare_periods", {"period_a": "month:2026-11", "period_b": "month:2026-10",
                                               "category": "Food"})
    assert (r["a"]["total"], r["b"]["total"], r["percent_change"]) == (850, 400, 112.5)
    r = await call(engine, "compare_periods", {"period_a": "this_month", "period_b": "last_month",
                                               "by_category": True})
    assert r["by_category"][0] == {"category": "Shopping", "a_total": 1200, "b_total": 0,
                                   "difference": 1200, "percent_change": None}
    assert sum(row["difference"] for row in r["by_category"]) == r["difference"]


@pytest.mark.asyncio
async def test_largest_and_find(engine):
    r = await call(engine, "largest_expenses", {"period": "last_90_days", "limit": 1})
    assert [(e["description"], e["amount"], e["category"]) for e in r["expenses"]] == [("dentist", 2500, "Health")]
    r = await call(engine, "find_expenses", {"period": "this_month", "limit": 2})
    assert [e["date"] for e in r["expenses"]] == ["2026-12-09", "2026-12-08"] and r["truncated"] is True
    r = await call(engine, "find_expenses", {"period": "all_time", "text": "electricity", "limit": 1})
    assert r["expenses"][0]["date"] == "2026-11-10" and r["truncated"] is False
    r = await call(engine, "find_expenses", {"period": "all_time", "text": "cafe"})
    assert r["expenses"][0]["merchant"] == "Cafe Test"


@pytest.mark.asyncio
async def test_monthly_trend(engine):
    r = await call(engine, "monthly_trend", {"months": 3})
    assert [(m["month"], m["total"], m["partial"]) for m in r["months"]] == [
        ("2026-10", 2900, False), ("2026-11", 1750, False), ("2026-12", 1600, True),
    ]
    assert (r["trend"], r["trend_change_pct"]) == ("drop", -39.7)
    r = await call(engine, "monthly_trend", {"months": 2})
    assert r["trend"] == "insufficient_data"                    # one full month is not a trend
    r = await call(engine, "monthly_trend", {"months": 12, "category": "Food"})
    assert len(r["months"]) == 12 and r["months"][0]["month"] == "2026-01"


@pytest.mark.asyncio
async def test_average_spend(engine):
    r = await call(engine, "average_spend", {"period": "this_month", "per": "day"})
    assert (r["average"], r["days"], r["note"]) == (177.78, 9, None)
    r = await call(engine, "average_spend", {"period": "this_month", "per": "week"})
    assert r["average"] == round(1600 / (9 / 7), 2)
    r = await call(engine, "average_spend", {"period": "this_month", "per": "month"})
    assert r["average"] == 1600 and "shorter than one month" in r["note"]
    r = await call(engine, "average_spend", {"period": "all_time"})
    days = (TODAY - date(2025, 12, 31)).days + 1
    assert r["from"] == "2025-12-31" and r["days"] == days and r["average"] == round(6850 / days, 2)
    r = await call(engine, "average_spend", {"period": "all_time"}, user=99)
    assert (r["average"], r["note"]) == (0.0, "no expenses yet")


@pytest.mark.asyncio
async def test_latest_plan(engine):
    r = await call(engine, "latest_plan")
    assert (r["plan_type"], r["projected_outcomes"]) == ("goal", {"monthly_savings": 5000})
    r = await call(engine, "latest_plan", {"plan_type": "budget"})
    assert r["explanation"] == "budget plan for user 1"
    r = await call(engine, "latest_plan", {"plan_type": "invest"})
    assert r == {"found": False, "plan_type": "invest"}


@pytest.mark.asyncio
async def test_bill_status_reports_stuck_bills_as_failed_without_writing(engine):
    r = await call(engine, "bill_status", {"status": "failed"})
    assert [(b["filename"], b["status"]) for b in r["bills"]] == [("stuck.jpg", "failed"), ("old.pdf", "failed")]
    r = await call(engine, "bill_status", {"status": "processing"})
    assert [b["filename"] for b in r["bills"]] == ["fresh.png"]
    r = await call(engine, "bill_status", {"limit": 1})
    assert [b["filename"] for b in r["bills"]] == ["fresh.png"]
    async with AsyncSession(engine) as s:                       # the tool changed nothing
        stuck = (await s.execute(text("SELECT status FROM bill_uploads WHERE original_filename='stuck.jpg'"))).scalar()
    assert stuck == "processing"


# ---------------------------------------------------------------------------
# Isolation and read-only
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_every_query_filters_on_user_id_first(engine):
    seen: list[str] = []

    def capture(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        for name in TOOLS:
            args = {"period_a": "this_month", "period_b": "last_month"} if name == "compare_periods" else {}
            await call(engine, name, args)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    selects = [s for s in seen if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) >= len(TOOLS)
    for sql in selects:
        assert re.search(r"\bWHERE (\w+\.)?user_id = \?", sql), sql
    assert not [s for s in seen if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER)", s, re.I)]


@pytest.mark.asyncio
async def test_other_user_sees_only_their_own(engine):
    r = await call(engine, "spend_total", {"period": "all_time"}, user=OTHER)
    assert r["total"] == 99999 + 88888
    r = await call(engine, "latest_plan", user=OTHER)
    assert r["projected_outcomes"] == {"monthly_savings": 10000}
    r = await call(engine, "bill_status", user=OTHER)
    assert [b["filename"] for b in r["bills"]] == ["theirs.pdf"]


@pytest.mark.asyncio
async def test_read_only_connection_refuses_writes(engine):
    async with read_only_connection(engine) as conn:
        with pytest.raises(OperationalError):
            await conn.execute(text("DELETE FROM expenses"))
    async with AsyncSession(engine) as s:                       # and the guard is lifted afterwards
        assert (await s.execute(text("SELECT COUNT(*) FROM expenses"))).scalar() == len(EXPENSES)
        await s.execute(text("UPDATE expenses SET description = description"))
        await s.commit()


# ---------------------------------------------------------------------------
# Shared with the existing analytics (one place for each sum)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_trends_use_the_same_queries(engine):
    async with AsyncSession(engine) as s:
        monthly = await trends.monthly_comparison(s, ME, today=TODAY)
        top = await trends.top_categories(s, ME, limit=2)
    assert monthly == {"current_month": 1600, "previous_month": 1750, "percent_change": -8.57}
    assert trends.classify_trend(monthly) == "volatile"
    assert top == [{"category": "health", "total": 2500}, {"category": "food", "total": 1500}]


# ---------------------------------------------------------------------------
# Catalogue and eval questions
# ---------------------------------------------------------------------------

CATALOGUE = json.loads((DATASET_DIR / "data_tools.json").read_text(encoding="utf-8"))


def test_registry_matches_catalogue():
    assert list(TOOLS) == list(CATALOGUE["tools"])
    for name, tool in TOOLS.items():
        spec = CATALOGUE["tools"][name]
        assert tool.does == spec["does"], name
        assert {a: s.catalogue() for a, s in tool.args.items()} == spec["args"], name


ANSWERABLE = [r for r in load_jsonl("data_questions") if r["answerable"]]


@pytest.mark.parametrize("row", ANSWERABLE, ids=[r["id"] for r in ANSWERABLE])
@pytest.mark.asyncio
async def test_every_eval_question_runs(engine, row):
    """Each labelled call runs against the seeded data. In a dependent question the second call's
    placeholder is filled from the first call's result, the way the agent will have to."""
    previous = None
    for call_spec in row["calls"]:
        args = dict(call_spec["args"])
        for key, value in args.items():
            if isinstance(value, str) and value.startswith("<"):
                if key == "period":
                    best = max(previous["months"], key=lambda m: m["total"])
                    args[key] = f"month:{best['month']}"
                elif key == "category":
                    args[key] = previous["categories"][0]["category"]
        previous = await call(engine, call_spec["tool"], args)
        assert isinstance(previous, dict)

"""The tool registry and the one way to run a tool: `run_tool`.

run_tool(name, args, user_id=...)
  1. refuses an unknown tool name;
  2. checks the arguments in code (args.validate_args);
  3. opens a separate database connection in a READ-ONLY transaction with a statement timeout;
  4. runs the tool with the logged-in user's id, which the caller takes from the JWT, never from
     the LLM; tools have no user argument, so a question about another user cannot be served;
  5. rolls the transaction back and returns {"tool", "args", "result"}.

The specs here must match evals/datasets/data_tools.json (tests/test_tools.py checks it).
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.models.bill import BILL_STATUSES
from app.tools import records, spending
from app.tools.args import Arg, BadArgs, UnknownTool, validate_args
from app.tools.context import Context
from app.tools.periods import DEFAULT_PERIOD, PeriodError
from app.tools.queries import require_user

logger = logging.getLogger("vaultai.tools")

STATEMENT_TIMEOUT_MS = 3000
PLAN_TYPES = ("budget", "invest", "goal", "simulate", "combined")

ToolFn = Callable[[AsyncConnection, int, dict, Context], Awaitable[dict]]


@dataclass(frozen=True)
class Tool:
    name: str
    does: str
    args: dict[str, Arg]
    fn: ToolFn


_PERIOD = Arg("period", default=DEFAULT_PERIOD)
_CATEGORY = Arg("category", optional=True)
_TEXT = Arg("string", optional=True, max_len=40)

TOOLS: dict[str, Tool] = {t.name: t for t in (
    Tool("spend_total",
         "Total spent and number of expenses in a period, optionally for one category or matching a text.",
         {"period": _PERIOD, "category": _CATEGORY, "text": _TEXT},
         spending.spend_total),
    Tool("spend_by_category",
         "Spending per category in a period, largest first, with each category's share of the total.",
         {"period": _PERIOD, "limit": Arg("int", default=7, min=1, max=7)},
         spending.spend_by_category),
    Tool("compare_periods",
         "Totals for two periods and the difference computed in code; optionally per category.",
         {"period_a": Arg("period"), "period_b": Arg("period"), "category": _CATEGORY,
          "by_category": Arg("bool", default=False)},
         spending.compare_periods),
    Tool("largest_expenses",
         "The biggest single expenses in a period.",
         {"period": _PERIOD, "category": _CATEGORY, "limit": Arg("int", default=5, min=1, max=10)},
         spending.largest_expenses),
    Tool("find_expenses",
         "List expenses in a period, newest first, optionally by category or by text in the description or merchant.",
         {"period": _PERIOD, "category": _CATEGORY, "text": _TEXT,
          "limit": Arg("int", default=20, min=1, max=50)},
         spending.find_expenses),
    Tool("monthly_trend",
         "Total per calendar month for the last N months (current month included) and a trend label.",
         {"months": Arg("int", default=6, min=2, max=12), "category": _CATEGORY},
         spending.monthly_trend),
    Tool("average_spend",
         "Average spent per day, week or month over a period (total divided by the number of days, weeks or months in it).",
         {"period": _PERIOD, "per": Arg("enum", default="day", values=("day", "week", "month")),
          "category": _CATEGORY},
         spending.average_spend),
    Tool("latest_plan",
         "The most recent saved plan, optionally of one type, with its projected outcomes and explanation.",
         {"plan_type": Arg("enum", optional=True, values=PLAN_TYPES)},
         records.latest_plan),
    Tool("bill_status",
         "Recent bill uploads and their status.",
         {"status": Arg("enum", optional=True, values=BILL_STATUSES),
          "limit": Arg("int", default=5, min=1, max=20)},
         records.bill_status),
)}


@asynccontextmanager
async def read_only_connection(engine: AsyncEngine):
    """A connection of its own whose transaction cannot write. Always rolled back.

    Postgres: SET TRANSACTION READ ONLY (any INSERT/UPDATE/DELETE/DDL fails) and a statement
    timeout. SQLite (tests only): PRAGMA query_only. Any other database is refused rather than
    run without a read-only guarantee.
    """
    async with engine.connect() as conn:
        dialect = conn.dialect.name
        if dialect == "postgresql":
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            await conn.execute(text(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}"))
        elif dialect == "sqlite":
            await conn.execute(text("PRAGMA query_only = ON"))
        else:
            raise RuntimeError(f"no read-only mode for database dialect {dialect!r}")
        try:
            yield conn
        finally:
            await conn.rollback()
            if dialect == "sqlite":
                await conn.execute(text("PRAGMA query_only = OFF"))
                await conn.commit()


async def run_tool(
    name: str,
    args: Any,
    *,
    user_id: int,
    engine: Optional[AsyncEngine] = None,
    today: Optional[date] = None,
    now: Optional[datetime] = None,
) -> dict:
    """Run one tool for the logged-in user. Raises ToolError (UnknownTool, BadArgs) on a bad call."""
    tool = TOOLS.get(name)
    if tool is None:
        raise UnknownTool(f"unknown tool {name!r}; tools: {', '.join(TOOLS)}")
    require_user(user_id)
    checked = validate_args(name, tool.args, args)
    ctx = Context(
        today=today or date.today(),
        now=now or datetime.now(UTC).replace(tzinfo=None),
    )
    if engine is None:
        from app.database import get_async_engine
        engine = get_async_engine()

    started = time.perf_counter()
    async with read_only_connection(engine) as conn:
        try:
            result = await tool.fn(conn, user_id, checked, ctx)
        except PeriodError as exc:                  # e.g. a period in the future
            raise BadArgs(f"{name}: {exc}") from None
    logger.info("tool %s ran in %.0f ms", name, (time.perf_counter() - started) * 1000)
    return {"tool": name, "args": checked, "result": result}

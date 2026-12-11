"""What the MCP gateway needs from the outside: a database engine and, for tests, a fixed 'today'.

Production uses the app's engine (app.database). Tests call `use(engine=..., today=...)` to point the
gateway at their own SQLite database, and `use()` with no arguments to go back.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

_engine: Optional[AsyncEngine] = None
_today: Optional[date] = None


def use(*, engine: Optional[AsyncEngine] = None, today: Optional[date] = None) -> None:
    global _engine, _today
    _engine, _today = engine, today


def engine() -> AsyncEngine:
    if _engine is not None:
        return _engine
    from app.database import get_async_engine
    return get_async_engine()


def today() -> Optional[date]:
    """None means the real date (run_tool then uses date.today())."""
    return _today


def session() -> AsyncSession:
    return AsyncSession(engine(), expire_on_commit=False)

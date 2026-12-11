"""V9 MCP write tools: off by default, need the "write" scope, run as the token's user only, go through
expense_service (lower-cased category, source "mcp"), refuse bad values, delete needs its own switch, have a
write rate limit, and are audited."""
from __future__ import annotations

import json
from datetime import date

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp import gateway
from app.mcp.server import build_server
from app.models.expense import Expense
from test_mcp import ME, OTHER, audit_rows, engine, make_token, payload  # noqa: F401  (engine is a fixture)

pytestmark = pytest.mark.asyncio

WRITE_TOOLS = {"add_expense", "update_expense"}


@pytest.fixture
def writes_on(monkeypatch):
    monkeypatch.setenv(gateway.WRITES_ENV, "true")


async def call(monkeypatch, raw: str, tool: str, args: dict, **build):
    monkeypatch.setenv(gateway.STDIO_TOKEN_ENV, raw)
    async with create_connected_server_and_client_session(build_server(**build)) as client:
        return await client.call_tool(tool, args)


async def tool_names(**build) -> set[str]:
    async with create_connected_server_and_client_session(build_server(**build)) as client:
        return {t.name for t in (await client.list_tools()).tools}


async def expenses_of(eng, user_id: int) -> list[Expense]:
    async with AsyncSession(eng) as db:
        return list((await db.execute(select(Expense).where(Expense.user_id == user_id).order_by(Expense.id))).scalars())


def error_text(result) -> str:
    assert result.isError, result.content[0].text
    return result.content[0].text


# ── switched off by default ────────────────────────────────────────────────────

async def test_write_tools_are_not_listed_unless_enabled(engine, monkeypatch):
    assert WRITE_TOOLS.isdisjoint(await tool_names())
    monkeypatch.setenv(gateway.WRITES_ENV, "true")
    names = await tool_names()
    assert WRITE_TOOLS <= names and "delete_expense" not in names
    monkeypatch.setenv(gateway.DELETE_ENV, "true")
    assert "delete_expense" in await tool_names()


async def test_turning_writes_off_stops_a_running_server(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME, write=True)
    server_built_with_writes = dict(enable_writes=True)
    monkeypatch.setenv(gateway.WRITES_ENV, "false")
    result = await call(monkeypatch, raw, "add_expense", {"amount": 10, "category": "Food"}, **server_built_with_writes)
    assert "turned off" in error_text(result)
    assert len(await expenses_of(engine, ME)) == 2                     # the two seeded expenses only
    assert (await audit_rows(engine))[-1].status == "denied"


async def test_read_token_cannot_write(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME)
    result = await call(monkeypatch, raw, "add_expense", {"amount": 10, "category": "Food"})
    assert "'write' scope" in error_text(result)
    assert (await audit_rows(engine))[-1].status == "denied"


# ── add / update / delete ──────────────────────────────────────────────────────

async def test_add_expense_runs_as_the_token_owner(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, OTHER, write=True)
    added = payload(await call(monkeypatch, raw, "add_expense", {
        "amount": 250, "category": "Transport", "description": "  Metro card ", "expense_date": "2026-12-08",
    }))["added"]
    assert added["category"] == "transport" and added["description"] == "Metro card"
    assert added["extra_data"] == {"source": "mcp"} and added["expense_date"] == "2026-12-08"
    rows = await expenses_of(engine, OTHER)
    assert rows[-1].id == added["id"] and rows[-1].amount == 250
    assert len(await expenses_of(engine, ME)) == 2                     # nothing landed on another user
    assert (await audit_rows(engine))[-1].tool == "add_expense"


async def test_add_expense_defaults_to_today(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME, write=True)
    added = payload(await call(monkeypatch, raw, "add_expense", {"amount": 5, "category": "Other"}))["added"]
    assert added["expense_date"] == date.today().isoformat()


@pytest.mark.parametrize("args, message", [
    ({"amount": 0, "category": "Food"}, "greater than 0"),
    ({"amount": -5, "category": "Food"}, "greater than 0"),
    ({"amount": 10, "category": "Rent"}, ""),
    ({"amount": 10, "category": "Food", "expense_date": "2030-01-01"}, "future"),
    ({"amount": 10, "category": "Food", "expense_date": "1999-12-31"}, "2000-01-01"),
    ({"amount": 10, "category": "Food", "description": "   "}, "empty"),
    ({"amount": 10, "category": "Food", "description": "x" * 256}, ""),
])
async def test_add_expense_refuses_bad_values(engine, monkeypatch, writes_on, args, message):
    _, raw = await make_token(engine, ME, write=True)
    assert message in error_text(await call(monkeypatch, raw, "add_expense", args))
    assert len(await expenses_of(engine, ME)) == 2


async def test_update_only_changes_given_fields_and_keeps_source(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME, write=True)
    mine = (await expenses_of(engine, ME))[0]
    updated = payload(await call(monkeypatch, raw, "update_expense", {"expense_id": mine.id, "amount": 220,
                                                                      "category": "Health"}))["updated"]
    assert updated["amount"] == 220 and updated["category"] == "health"
    assert updated["description"] == mine.description and updated["expense_date"] == mine.expense_date.isoformat()


async def test_cannot_update_or_delete_another_users_expense(engine, monkeypatch, writes_on):
    monkeypatch.setenv(gateway.DELETE_ENV, "true")
    _, raw = await make_token(engine, ME, write=True)
    theirs = (await expenses_of(engine, OTHER))[0]
    assert "not found" in error_text(await call(monkeypatch, raw, "update_expense",
                                                {"expense_id": theirs.id, "amount": 1}))
    assert "not found" in error_text(await call(monkeypatch, raw, "delete_expense", {"expense_id": theirs.id}))
    after = (await expenses_of(engine, OTHER))[0]
    assert after.amount == theirs.amount == 99999


async def test_update_needs_at_least_one_field(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME, write=True)
    mine = (await expenses_of(engine, ME))[0]
    assert "at least one" in error_text(await call(monkeypatch, raw, "update_expense", {"expense_id": mine.id}))


async def test_delete_needs_its_own_switch(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME, write=True)
    mine = (await expenses_of(engine, ME))[0]
    result = await call(monkeypatch, raw, "delete_expense", {"expense_id": mine.id})
    assert result.isError                                                # not even listed without MCP_ENABLE_DELETE
    monkeypatch.setenv(gateway.DELETE_ENV, "true")
    deleted = payload(await call(monkeypatch, raw, "delete_expense", {"expense_id": mine.id}))["deleted"]
    assert deleted["id"] == mine.id
    assert mine.id not in {e.id for e in await expenses_of(engine, ME)}


async def test_write_rate_limit(engine, monkeypatch, writes_on):
    monkeypatch.setattr(gateway, "MCP_WRITE_RATE_LIMIT", 2)
    _, raw = await make_token(engine, ME, write=True)
    for _ in range(2):
        assert not (await call(monkeypatch, raw, "add_expense", {"amount": 1, "category": "Food"})).isError
    assert "Too many changes" in error_text(await call(monkeypatch, raw, "add_expense", {"amount": 1, "category": "Food"}))
    assert not (await call(monkeypatch, raw, "spend_total", {})).isError   # reads are not blocked by the write limit
    assert [r.status for r in await audit_rows(engine)] == ["ok", "ok", "rate_limited", "ok"]


async def test_write_output_is_cleaned_json(engine, monkeypatch, writes_on):
    _, raw = await make_token(engine, ME, write=True)
    text = (await call(monkeypatch, raw, "add_expense", {"amount": 3, "category": "Food", "description": "tea\x1b"})).content[0].text
    assert json.loads(text)["added"]["description"] == "tea"           # the control character never reaches the client

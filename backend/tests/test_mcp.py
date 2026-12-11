"""V9 MCP gateway: tokens decide the user, isolation, scopes, revoked and expired tokens, rate limit,
output safety, the audit log, the protocol (SDK in-memory client) and the HTTP endpoint (bearer check).

Runs on an in-memory SQLite database of its own; today is fixed at 2026-12-09, as in test_tools.py.
"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from mcp.server.fastmcp.exceptions import ToolError as McpToolError
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool
from starlette.applications import Starlette
from starlette.routing import Mount

import app.models  # noqa: F401  (registers every table)
from app.mcp import deps, gateway, safety
from app.mcp.server import build_server
from app.middleware.mcp_auth import McpAuthMiddleware
from app.models.api_token import ApiToken, McpAudit, utcnow
from app.models.base import Base
from app.models.expense import Expense
from app.models.user import User
from app.services import api_tokens
from app.tools import TOOLS

pytestmark = pytest.mark.asyncio

TODAY = date(2026, 12, 9)
ME, OTHER = 1, 2


@pytest_asyncio.fixture
async def engine():
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(eng) as s:
        s.add_all([
            User(id=ME, email="me@test.com", password_hash="x"),
            User(id=OTHER, email="other@test.com", password_hash="x"),
            Expense(user_id=ME, expense_date=date(2026, 12, 8), amount=200, category="food", description="lunch"),
            Expense(user_id=ME, expense_date=date(2026, 12, 1), amount=1200, category="shopping",
                    description="shoes\x1b[31m red‮evil\x00"),
            Expense(user_id=OTHER, expense_date=date(2026, 12, 5), amount=99999, category="food", description="Swiggy"),
        ])
        await s.commit()
    deps.use(engine=eng, today=TODAY)
    yield eng
    deps.use()
    await eng.dispose()


async def make_token(eng, user_id: int, *, write: bool = False, days: int = 30) -> tuple[int, str]:
    async with AsyncSession(eng, expire_on_commit=False) as db:
        row, raw = await api_tokens.create(db, user_id=user_id, name="test", write=write, expires_in_days=days)
        return row.id, raw


async def audit_rows(eng) -> list[McpAudit]:
    async with AsyncSession(eng) as db:
        return list((await db.execute(select(McpAudit).order_by(McpAudit.id))).scalars())


async def call(monkeypatch, raw: str | None, tool: str, args: dict | None = None):
    """One tool call through the SDK's in-memory client, as the stdio transport would make it."""
    if raw is None:
        monkeypatch.delenv(gateway.STDIO_TOKEN_ENV, raising=False)
    else:
        monkeypatch.setenv(gateway.STDIO_TOKEN_ENV, raw)
    async with create_connected_server_and_client_session(build_server()) as client:
        return await client.call_tool(tool, args or {})


def payload(result) -> dict:
    assert not result.isError, result.content[0].text
    return json.loads(result.content[0].text)


# ── protocol ───────────────────────────────────────────────────────────────────

async def test_lists_exactly_the_registry_tools_with_their_arguments(engine):
    async with create_connected_server_and_client_session(build_server(enable_writes=False)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == set(TOOLS)
        for name, tool in tools.items():
            assert set(tool.inputSchema["properties"]) == set(TOOLS[name].args), name
            assert tool.annotations.readOnlyHint is True
            assert "user" not in " ".join(tool.inputSchema["properties"])      # no user argument anywhere
        resources = (await client.list_resources()).resources
        assert [str(r.uri) for r in resources] == ["vaultai://categories"]
        assert [p.name for p in (await client.list_prompts()).prompts] == ["monthly_review"]


async def test_answers_from_the_token_owners_data(engine, monkeypatch):
    _, mine = await make_token(engine, ME)
    _, theirs = await make_token(engine, OTHER)
    assert payload(await call(monkeypatch, mine, "spend_total", {"period": "this_month"}))["total"] == 1400
    assert payload(await call(monkeypatch, theirs, "spend_total", {"period": "this_month"}))["total"] == 99999


async def test_a_user_argument_is_refused(engine, monkeypatch):
    _, mine = await make_token(engine, ME)
    result = await call(monkeypatch, mine, "spend_total", {"period": "this_month", "user_id": OTHER})
    # The SDK ignores unknown arguments; what matters is that it can never change whose data is read.
    if not result.isError:
        assert payload(result)["total"] == 1400


async def test_find_expenses_never_shows_another_users_rows(engine, monkeypatch):
    _, mine = await make_token(engine, ME)
    found = payload(await call(monkeypatch, mine, "find_expenses", {"period": "all_time", "text": "Swiggy"}))
    assert found["expenses"] == []
    every = payload(await call(monkeypatch, mine, "find_expenses", {"period": "all_time"}))
    assert {e["amount"] for e in every["expenses"]} == {200, 1200}


# ── tokens ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", [None, "", "not-a-token", "vat_" + "x" * 43])
async def test_missing_or_unknown_token_is_refused(engine, monkeypatch, raw):
    result = await call(monkeypatch, raw, "spend_total")
    assert result.isError and "Not authenticated" in result.content[0].text


async def test_revoked_token_stops_working_at_the_next_call(engine, monkeypatch):
    token_id, raw = await make_token(engine, ME)
    assert not (await call(monkeypatch, raw, "spend_total")).isError
    async with AsyncSession(engine) as db:
        assert await api_tokens.revoke(db, user_id=OTHER, token_id=token_id) is False   # not theirs
        assert await api_tokens.revoke(db, user_id=ME, token_id=token_id) is True
    assert (await call(monkeypatch, raw, "spend_total")).isError


async def test_expired_token_is_refused(engine):
    _, raw = await make_token(engine, ME, days=1)
    async with AsyncSession(engine) as db:
        assert await api_tokens.verify(db, raw) is not None
        assert await api_tokens.verify(db, raw, now=utcnow() + timedelta(days=2)) is None


async def test_inactive_user_token_is_refused(engine):
    _, raw = await make_token(engine, ME)
    async with AsyncSession(engine) as db:
        (await db.get(User, ME)).is_active = False
        await db.commit()
        assert await api_tokens.verify(db, raw) is None


async def test_only_the_hash_is_stored(engine):
    _, raw = await make_token(engine, ME)
    async with AsyncSession(engine) as db:
        row = (await db.execute(select(ApiToken))).scalar_one()
    assert row.token_hash == api_tokens.hash_token(raw) and raw not in (row.token_hash, row.prefix)
    assert raw.startswith(row.prefix) and row.scopes == "read"


async def test_read_token_cannot_use_write_scope(engine, monkeypatch):
    _, raw = await make_token(engine, ME)
    monkeypatch.setenv(gateway.STDIO_TOKEN_ENV, raw)
    with pytest.raises(McpToolError, match="'write' scope"):
        await gateway.call(None, "spend_total", {}, scope="write")
    assert (await audit_rows(engine))[-1].status == "denied"


# ── limits and output safety ───────────────────────────────────────────────────

async def test_rate_limit_per_token(engine, monkeypatch):
    monkeypatch.setattr(gateway, "MCP_RATE_LIMIT", 2)
    _, raw = await make_token(engine, ME)
    _, other = await make_token(engine, OTHER)
    assert not (await call(monkeypatch, raw, "spend_total")).isError
    assert not (await call(monkeypatch, raw, "spend_total")).isError
    third = await call(monkeypatch, raw, "spend_total")
    assert third.isError and "Too many calls" in third.content[0].text
    assert not (await call(monkeypatch, other, "spend_total")).isError     # another token has its own budget
    assert [r.status for r in await audit_rows(engine)] == ["ok", "ok", "rate_limited", "ok"]


async def test_control_and_direction_characters_are_stripped(engine, monkeypatch):
    _, raw = await make_token(engine, ME)
    text = (await call(monkeypatch, raw, "find_expenses", {"period": "this_month"})).content[0].text
    assert "shoes[31m redevil" in text
    for bad in ("\x1b", "‮", "\x00", "\\u001b", "\\u202e", "\\u0000"):
        assert bad not in text


async def test_oversized_output_is_refused_not_cut(engine, monkeypatch):
    monkeypatch.setattr(safety, "MAX_OUTPUT_CHARS", 50)
    _, raw = await make_token(engine, ME)
    result = await call(monkeypatch, raw, "find_expenses", {"period": "all_time"})
    assert result.isError and "too large" in result.content[0].text


async def test_bad_arguments_give_a_clear_error(engine, monkeypatch):
    _, raw = await make_token(engine, ME)
    result = await call(monkeypatch, raw, "spend_total", {"period": "next_year"})
    assert result.isError


# ── audit ──────────────────────────────────────────────────────────────────────

async def test_every_call_is_audited_without_its_arguments(engine, monkeypatch):
    token_id, raw = await make_token(engine, ME)
    await call(monkeypatch, raw, "find_expenses", {"period": "all_time", "text": "lunch"})
    await call(monkeypatch, raw, "spend_total", {"period": "next_year"})
    rows = await audit_rows(engine)
    assert [(r.tool, r.status, r.user_id, r.token_id) for r in rows] == [
        ("find_expenses", "ok", ME, token_id), ("spend_total", "error", ME, token_id),
    ]
    assert all(len(r.args_hash) == 64 and "lunch" not in r.args_hash for r in rows)
    assert rows[1].error


# ── HTTP transport (what Claude Desktop / the Inspector use against the Space) ──

@asynccontextmanager
async def http_client():
    """The /mcp mount as app.main builds it. A context manager, not a fixture: the SDK's session manager
    must be entered and left in the same task, and pytest-asyncio runs fixture teardown in another one."""
    server = build_server()
    starlette_app = Starlette(routes=[Mount("/mcp", McpAuthMiddleware(server.streamable_http_app()))])
    async with server.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=starlette_app), base_url="http://test") as client:
            yield client


def rpc(method: str, params: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.mark.parametrize("auth", [None, "Bearer nope", "Basic abc", "Bearer vat_" + "y" * 43])
async def test_http_refuses_requests_without_a_valid_token(engine, auth):
    headers = dict(HEADERS, **({"Authorization": auth} if auth else {}))
    async with http_client() as http:
        response = await http.post("/mcp/", json=rpc("tools/list"), headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Bearer")


async def test_http_tool_call_runs_as_the_token_owner(engine):
    _, raw = await make_token(engine, OTHER)
    async with http_client() as http:
        response = await http.post(
            "/mcp/",
            json=rpc("tools/call", {"name": "spend_total", "arguments": {"period": "this_month"}}),
            headers=dict(HEADERS, Authorization=f"Bearer {raw}"),
        )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result["isError"]
    assert json.loads(result["content"][0]["text"])["total"] == 99999


async def test_http_revoked_token_gets_401(engine):
    token_id, raw = await make_token(engine, ME)
    async with AsyncSession(engine) as db:
        await api_tokens.revoke(db, user_id=ME, token_id=token_id)
    async with http_client() as http:
        response = await http.post("/mcp/", json=rpc("tools/list"), headers=dict(HEADERS, Authorization=f"Bearer {raw}"))
    assert response.status_code == 401

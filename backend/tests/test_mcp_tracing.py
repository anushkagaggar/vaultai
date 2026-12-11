"""V9: each MCP tool call is one Langfuse trace "mcp <tool>" tagged "mcp", with the user only as a hash and the
arguments only as a hash; tracing failures never break a call; nothing is sent when tracing is off."""
from __future__ import annotations

import contextlib

import pytest
import langfuse

from app.observability import tracing
from test_mcp import ME, call, engine, make_token, payload  # noqa: F401  (engine is a fixture)
from test_tracing import FakeLangfuse

pytestmark = pytest.mark.asyncio


@pytest.fixture
def attrs(monkeypatch):
    """What propagate_attributes (trace name, tags, metadata) was called with."""
    seen: list[dict] = []

    @contextlib.contextmanager
    def fake_propagate(**kwargs):
        seen.append(kwargs)
        yield

    monkeypatch.setattr(langfuse, "propagate_attributes", fake_propagate)
    return seen


async def test_a_tool_call_is_one_tagged_trace_without_the_users_text(engine, monkeypatch, attrs):
    client = FakeLangfuse()
    tracing.use_client(client)
    _, raw = await make_token(engine, ME)
    payload(await call(monkeypatch, raw, "find_expenses", {"period": "all_time", "text": "lunch"}))

    [span] = client.observations
    assert span.name == "mcp find_expenses"
    assert attrs == [{"trace_name": "mcp find_expenses", "tags": ["mcp", "mcp-read"],
                      "metadata": {"source": "mcp", "tool": "find_expenses", "scope": "read",
                                   "user_hash": tracing.user_hash(ME)}}]
    sent = repr(span.kwargs) + repr(span.updates)
    assert "lunch" not in sent and "1200" not in sent                  # neither the argument nor the answer
    assert span.merged()["output"]["status"] == "ok" and span.ended


async def test_refused_calls_are_marked(engine, monkeypatch, attrs):
    client = FakeLangfuse()
    tracing.use_client(client)
    _, raw = await make_token(engine, ME)
    assert (await call(monkeypatch, raw, "spend_total", {"period": "next_year"})).isError
    merged = client.observations[0].merged()
    assert merged["output"]["status"] == "error" and merged["level"] == "ERROR"


async def test_a_broken_tracing_sdk_never_breaks_the_call(engine, monkeypatch, attrs):
    tracing.use_client(FakeLangfuse(fail_enter=True, fail_update=True, fail_exit=True))
    _, raw = await make_token(engine, ME)
    assert payload(await call(monkeypatch, raw, "spend_total", {"period": "this_month"}))["total"] == 1400


async def test_nothing_is_sent_when_tracing_is_off(engine, monkeypatch, attrs):
    _, raw = await make_token(engine, ME)                              # conftest: no Langfuse keys
    assert not (await call(monkeypatch, raw, "spend_total", {})).isError
    assert attrs == []

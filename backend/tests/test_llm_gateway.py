"""
Tests for app/llm/gateway.py, the legacy wrappers in app/llm/client.py, and the three
explain nodes that now call the gateway.

No real network calls: HTTP goes through httpx.MockTransport, and the nodes are tested with
a fake `llm_chat`. Sleeping between retries is replaced with a recorder so tests are instant.

Run with:
    pytest tests/test_llm_gateway.py -v
"""

from __future__ import annotations

import importlib
import json

import httpx
import pytest

from app.agents.State import make_initial_state
from app.llm import client as llm_client
from app.llm import gateway

pytestmark = pytest.mark.asyncio

MESSAGES = [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------

def _http(handler) -> httpx.AsyncClient:
    """An httpx client whose every request is answered by `handler` (no network)."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _ok(text: str = "hello", usage: bool = True, finish_reason: str = "stop") -> httpx.Response:
    body: dict = {"choices": [{"message": {"content": text}, "finish_reason": finish_reason}]}
    if usage:
        body["usage"] = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    return httpx.Response(200, json=body)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Give every test an API key and an empty observer list, and restore both afterwards."""
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    # A developer's .env may set LLM_REASONING_EFFORT; tests must not depend on it.
    monkeypatch.setattr(gateway, "_DEFAULT_REASONING_EFFORT", None)
    saved = list(gateway._observers)
    gateway._observers.clear()
    yield
    gateway._observers[:] = saved


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """Replace the retry sleep with a recorder."""
    recorded: list[float] = []

    async def fake_sleep(delay_s: float) -> None:
        recorded.append(delay_s)

    monkeypatch.setattr(gateway, "_sleep", fake_sleep)
    return recorded


# ---------------------------------------------------------------------------
# chat(): success path
# ---------------------------------------------------------------------------

async def test_chat_returns_text_usage_and_sends_expected_request():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return _ok("  hi there ")

    async with _http(handler) as http:
        result = await gateway.chat(
            MESSAGES, model="m1", temperature=0.1, max_tokens=50, node="t", client=http
        )

    assert result.text == "  hi there "            # returned exactly as the model produced it
    assert (result.prompt_tokens, result.completion_tokens, result.total_tokens) == (11, 7, 18)
    assert result.model == "m1"
    assert result.attempts == 1
    assert result.finish_reason == "stop"
    assert result.latency_s >= 0

    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert seen["body"] == {
        "model": "m1",
        "messages": MESSAGES,
        "temperature": 0.1,
        "max_tokens": 50,
    }


async def test_chat_json_mode_adds_response_format():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return _ok('{"a": 1}')

    async with _http(handler) as http:
        await gateway.chat(MESSAGES, json_mode=True, client=http)

    assert seen["body"]["response_format"] == {"type": "json_object"}


async def test_reasoning_effort_is_sent_when_given_and_defaults_from_the_environment(monkeypatch):
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _ok()

    async with _http(handler) as http:
        await gateway.chat(MESSAGES, model="m1", client=http)                              # nothing set
        await gateway.chat(MESSAGES, model="m1", reasoning_effort="low", client=http)      # explicit
        monkeypatch.setattr(gateway, "_DEFAULT_REASONING_EFFORT", "medium")
        await gateway.chat(MESSAGES, model="m1", client=http)                              # env default
        await gateway.chat(MESSAGES, model="m1", reasoning_effort="high", client=http)     # explicit wins

    assert "reasoning_effort" not in bodies[0]          # a non-reasoning model never gets the parameter
    assert bodies[1]["reasoning_effort"] == "low"
    assert bodies[2]["reasoning_effort"] == "medium"
    assert bodies[3]["reasoning_effort"] == "high"


async def test_default_model_is_not_the_retired_one():
    assert gateway.DEFAULT_MODEL != "llama-3.1-8b-instant"
    assert gateway.DEFAULT_MODEL  # never empty


async def test_gpt_oss_models_get_low_effort_automatically(monkeypatch):
    """Without any env var, a reasoning model must still be told to think briefly."""
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _ok()

    async with _http(handler) as http:
        await gateway.chat(MESSAGES, model="openai/gpt-oss-20b", client=http)                    # auto
        await gateway.chat(MESSAGES, model="openai/gpt-oss-120b", client=http)                   # auto, other size
        await gateway.chat(MESSAGES, model="openai/gpt-oss-20b", reasoning_effort="high", client=http)
        monkeypatch.setattr(gateway, "_DEFAULT_REASONING_EFFORT", "medium")
        await gateway.chat(MESSAGES, model="openai/gpt-oss-20b", client=http)                    # env beats auto
        await gateway.chat(MESSAGES, model="llama-3.3-70b-versatile", client=http)               # env applies to all

    assert [b.get("reasoning_effort") for b in bodies] == ["low", "low", "high", "medium", "medium"]


async def test_auto_effort_does_not_touch_other_models():
    assert gateway._effective_effort("llama-3.3-70b-versatile") is None
    assert gateway._effective_effort("openai/gpt-oss-20b") == "low"
    assert gateway._effective_effort("openai/gpt-oss-20b", "high") == "high"


async def test_empty_completion_is_an_error_and_records_why():
    """A reasoning model can spend all max_tokens thinking and return content == ''."""
    records: list[gateway.LLMCallRecord] = []
    gateway.add_observer(records.append)

    def handler(request: httpx.Request) -> httpx.Response:
        return _ok("", finish_reason="length")

    async with _http(handler) as http:
        with pytest.raises(gateway.LLMResponseError) as excinfo:
            await gateway.chat(MESSAGES, node="empty", client=http)

    assert "empty completion" in str(excinfo.value)
    assert "finish_reason=length" in str(excinfo.value)

    assert records[0].status == "bad_response"
    assert records[0].finish_reason == "length"
    assert records[0].completion_tokens == 7        # usage is still recorded for diagnosis


async def test_whitespace_only_completion_is_also_an_error():
    async with _http(lambda request: _ok("  \n  ")) as http:
        with pytest.raises(gateway.LLMResponseError):
            await gateway.chat(MESSAGES, client=http)


async def test_chat_tolerates_missing_usage():
    async with _http(lambda request: _ok("x", usage=False)) as http:
        result = await gateway.chat(MESSAGES, client=http)

    assert result.text == "x"
    assert result.total_tokens is None


async def test_chat_rejects_empty_messages():
    with pytest.raises(ValueError):
        await gateway.chat([])


# ---------------------------------------------------------------------------
# chat(): configuration, retries and errors
# ---------------------------------------------------------------------------

async def test_missing_api_key_raises_config_error_without_calling_the_api(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok()

    async with _http(handler) as http:
        with pytest.raises(gateway.LLMConfigError) as excinfo:
            await gateway.chat(MESSAGES, client=http)

    assert str(excinfo.value) == "GROQ_API_KEY not configured"
    assert isinstance(excinfo.value, ValueError)    # the old client raised ValueError here
    assert calls == []


async def test_server_error_is_retried_then_succeeds(sleeps):
    responses = iter([httpx.Response(500, text="oops"), _ok("recovered")])

    async with _http(lambda request: next(responses)) as http:
        result = await gateway.chat(MESSAGES, client=http)

    assert result.text == "recovered"
    assert result.attempts == 2
    assert sleeps == [0.5]


async def test_429_honours_retry_after_header(sleeps):
    responses = iter([
        httpx.Response(429, headers={"retry-after": "2"}, text="slow down"),
        _ok(),
    ])

    async with _http(lambda request: next(responses)) as http:
        result = await gateway.chat(MESSAGES, client=http)

    assert result.attempts == 2
    assert sleeps == [2.0]


async def test_persistent_server_error_gives_up_after_max_retries(sleeps):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, text="unavailable")

    async with _http(handler) as http:
        with pytest.raises(gateway.LLMHTTPError) as excinfo:
            await gateway.chat(MESSAGES, max_retries=2, client=http)

    assert len(calls) == 3                          # first try + 2 retries
    assert sleeps == [0.5, 1.0]                     # exponential back-off
    assert excinfo.value.status_code == 503
    assert str(excinfo.value) == "Groq HTTP 503: unavailable"


async def test_client_error_is_not_retried(sleeps):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, text="bad request")

    async with _http(handler) as http:
        with pytest.raises(gateway.LLMHTTPError) as excinfo:
            await gateway.chat(MESSAGES, client=http)

    assert len(calls) == 1
    assert sleeps == []
    assert excinfo.value.status_code == 400
    assert excinfo.value.body == "bad request"


async def test_timeout_raises_timeout_error_and_is_not_retried(sleeps):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("too slow", request=request)

    async with _http(handler) as http:
        with pytest.raises(gateway.LLMTimeoutError) as excinfo:
            await gateway.chat(MESSAGES, timeout_s=5, client=http)

    assert str(excinfo.value) == "Groq timed out after 5s"
    assert len(calls) == 1
    assert sleeps == []


async def test_connection_error_is_retried_then_reported(sleeps):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ConnectError("down", request=request)

    async with _http(handler) as http:
        with pytest.raises(gateway.LLMConnectionError):
            await gateway.chat(MESSAGES, max_retries=1, client=http)

    assert len(calls) == 2


async def test_malformed_replies_raise_response_error():
    async with _http(lambda request: httpx.Response(200, json={"nope": 1})) as http:
        with pytest.raises(gateway.LLMResponseError):
            await gateway.chat(MESSAGES, client=http)

    async with _http(lambda request: httpx.Response(200, text="<html>not json</html>")) as http:
        with pytest.raises(gateway.LLMResponseError):
            await gateway.chat(MESSAGES, client=http)


async def test_every_gateway_error_is_an_llm_error():
    for error_type in (
        gateway.LLMConfigError,
        gateway.LLMTimeoutError,
        gateway.LLMConnectionError,
        gateway.LLMResponseError,
    ):
        assert issubclass(error_type, gateway.LLMError)
    assert issubclass(gateway.LLMHTTPError, gateway.LLMError)


# ---------------------------------------------------------------------------
# Observers (how Prometheus / Langfuse will attach in later V4 steps)
# ---------------------------------------------------------------------------

async def test_observer_receives_a_record_for_a_successful_call():
    records: list[gateway.LLMCallRecord] = []
    gateway.add_observer(records.append)

    async with _http(lambda request: _ok("hello")) as http:
        await gateway.chat(MESSAGES, model="m1", node="obs-node", client=http)

    assert len(records) == 1
    record = records[0]
    assert record.status == "ok"
    assert record.node == "obs-node"
    assert record.model == "m1"
    assert record.attempts == 1
    assert record.total_tokens == 18
    assert record.output == "hello"
    assert record.messages == MESSAGES
    assert record.latency_s >= 0


async def test_observer_receives_a_record_for_a_failed_call():
    records: list[gateway.LLMCallRecord] = []
    gateway.add_observer(records.append)

    async with _http(lambda request: httpx.Response(400, text="nope")) as http:
        with pytest.raises(gateway.LLMHTTPError):
            await gateway.chat(MESSAGES, node="bad", client=http)

    assert records[0].status == "http_error"
    assert records[0].http_status == 400
    assert records[0].error == "Groq HTTP 400: nope"
    assert records[0].output is None


async def test_config_error_is_reported_to_observers(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    records: list[gateway.LLMCallRecord] = []
    gateway.add_observer(records.append)

    with pytest.raises(gateway.LLMConfigError):
        await gateway.chat(MESSAGES, node="cfg")

    assert records[0].status == "config_error"
    assert records[0].attempts == 0


async def test_a_crashing_observer_never_breaks_the_call():
    def broken(record: gateway.LLMCallRecord) -> None:
        raise RuntimeError("observer bug")

    gateway.add_observer(broken)

    async with _http(lambda request: _ok("still works")) as http:
        result = await gateway.chat(MESSAGES, client=http)

    assert result.text == "still works"


async def test_remove_observer_stops_notifications():
    records: list[gateway.LLMCallRecord] = []
    gateway.add_observer(records.append)
    gateway.remove_observer(records.append)

    async with _http(lambda request: _ok()) as http:
        await gateway.chat(MESSAGES, client=http)

    assert records == []


# ---------------------------------------------------------------------------
# chat_stream()
# ---------------------------------------------------------------------------

_SSE = (
    'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
    "data: not-json\n\n"
    'data: {"choices":[{"delta":{}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
    "data: [DONE]\n\n"
)


async def test_chat_stream_yields_chunks_and_skips_malformed_lines():
    records: list[gateway.LLMCallRecord] = []
    gateway.add_observer(records.append)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, content=_SSE.encode(), headers={"content-type": "text/event-stream"}
        )

    async with _http(handler) as http:
        chunks = [c async for c in gateway.chat_stream(MESSAGES, node="s", client=http)]

    assert chunks == ["Hel", "lo"]
    assert seen["body"]["stream"] is True
    assert records[0].streamed is True
    assert records[0].status == "ok"
    assert records[0].output == "Hello"


async def test_chat_stream_http_error_includes_body():
    async with _http(lambda request: httpx.Response(401, text="bad key")) as http:
        with pytest.raises(gateway.LLMHTTPError) as excinfo:
            async for _ in gateway.chat_stream(MESSAGES, client=http):
                pass

    assert excinfo.value.status_code == 401
    assert "bad key" in str(excinfo.value)


async def test_chat_stream_missing_key_raises_config_error(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    with pytest.raises(gateway.LLMConfigError):
        async for _ in gateway.chat_stream(MESSAGES):
            pass


# ---------------------------------------------------------------------------
# Legacy wrappers in llm/client.py (used by orchestrator/runner.py and insight_service.py)
# ---------------------------------------------------------------------------

async def test_generate_explanation_delegates_to_the_gateway(monkeypatch):
    captured: dict = {}

    async def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        captured.update(kwargs)
        return gateway.LLMResult(
            text="an insight", model="x", prompt_tokens=1, completion_tokens=1,
            total_tokens=2, latency_s=0.0, attempts=1,
        )

    monkeypatch.setattr(llm_client, "chat", fake_chat)

    text = await llm_client.generate_explanation("explain my spending")

    assert text == "an insight"
    assert captured["messages"] == [{"role": "user", "content": "explain my spending"}]
    assert captured["temperature"] == 0.7
    assert captured["max_tokens"] == 1000
    assert captured["timeout_s"] == 120.0
    assert captured["node"] == "insight_explanation"


# ---------------------------------------------------------------------------
# The three explain nodes
# ---------------------------------------------------------------------------

NODE_CASES = [
    ("app.agents.budget.nodes", "budget_explain"),
    ("app.agents.goal.nodes", "goal_explain"),
    ("app.agents.invest.nodes", "invest_explain"),
]


def _fake_result(text: str) -> gateway.LLMResult:
    return gateway.LLMResult(
        text=text, model="m", prompt_tokens=1, completion_tokens=2,
        total_tokens=3, latency_s=0.1, attempts=1,
    )


@pytest.mark.parametrize("module_path, fn_name", NODE_CASES)
async def test_explain_node_returns_the_stripped_llm_text(monkeypatch, module_path, fn_name):
    module = importlib.import_module(module_path)
    captured: dict = {}

    async def fake_chat(messages, **kwargs):
        captured["messages"] = messages
        captured.update(kwargs)
        return _fake_result("  A short plan.  ")

    monkeypatch.setattr(module, "llm_chat", fake_chat)
    state = make_initial_state("42", "help me", {})

    result = await getattr(module, fn_name)(state)

    assert result["llm_explanation"] == "A short plan."
    assert not result["degraded"]
    assert result["graph_trace"][-1] == fn_name

    assert captured["node"] == fn_name
    assert captured["temperature"] == 0.2
    assert captured["max_tokens"] == 300
    assert captured["timeout_s"] == module.GROQ_TIMEOUT_S
    assert [m["role"] for m in captured["messages"]] == ["system", "user"]


@pytest.mark.parametrize("module_path, fn_name", NODE_CASES)
@pytest.mark.parametrize(
    "error, expected_reason",
    [
        (gateway.LLMConfigError("GROQ_API_KEY not configured"), "GROQ_API_KEY not configured"),
        (gateway.LLMTimeoutError("Groq timed out after 15s"), "Groq timed out after 15s"),
        (gateway.LLMHTTPError(429, "rate limited"), "Groq HTTP 429: rate limited"),
        (
            gateway.LLMResponseError("Groq returned an empty completion, finish_reason=length"),
            "Groq returned an empty completion, finish_reason=length",
        ),
        (RuntimeError("boom"), "Groq call failed: RuntimeError: boom"),
    ],
)
async def test_explain_node_degrades_gracefully_on_llm_failure(
    monkeypatch, module_path, fn_name, error, expected_reason
):
    module = importlib.import_module(module_path)

    async def failing_chat(messages, **kwargs):
        raise error

    monkeypatch.setattr(module, "llm_chat", failing_chat)
    state = make_initial_state("42", "help me", {})

    result = await getattr(module, fn_name)(state)

    assert result["llm_explanation"] is None
    assert result["degraded"] is True
    assert result["audit_payload"]["degradation_reasons"] == [expected_reason]
    assert result["graph_trace"][-1] == fn_name

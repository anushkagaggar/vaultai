"""Tests for app/observability/tracing.py, the gateway span hook and the graph-node wrapper.

A FakeLangfuse records what the app asks the SDK to do, so nothing here needs the real
`langfuse` package, an account, or the network.
"""
from __future__ import annotations

import sys
import types

import httpx
import pytest
from fastapi import FastAPI, Request

from app.llm import gateway
from app.observability import request_id as rid
from app.observability import tracing
from app.observability.request_id import RequestIdMiddleware
from app.observability.tracing import (
    SafeSpan,
    TracingMiddleware,
    redact,
    redact_messages,
    traced_node,
    user_hash,
)


# ---------------------------------------------------------------------------
# A fake Langfuse client
# ---------------------------------------------------------------------------

class FakeObservation:
    def __init__(self, kind: str, kwargs: dict, fail_update: bool = False) -> None:
        self.kind = kind
        self.kwargs = kwargs
        self.updates: list[dict] = []
        self.ended = False
        self.exit_args = None
        self.fail_update = fail_update

    @property
    def name(self) -> str:
        return self.kwargs["name"]

    def merged(self) -> dict:
        """All update() calls folded together (later values win; metadata dicts are merged)."""
        out: dict = {}
        for update in self.updates:
            for key, value in update.items():
                if key == "metadata" and isinstance(value, dict):
                    out.setdefault("metadata", {}).update(value)
                else:
                    out[key] = value
        return out

    def update(self, **kwargs) -> None:
        if self.fail_update:
            raise RuntimeError("SDK update failed")
        self.updates.append(kwargs)

    def end(self) -> None:
        self.ended = True


class _ContextManager:
    def __init__(self, obs: FakeObservation, fail_enter: bool, fail_exit: bool) -> None:
        self.obs, self.fail_enter, self.fail_exit = obs, fail_enter, fail_exit

    def __enter__(self) -> FakeObservation:
        if self.fail_enter:
            raise RuntimeError("SDK enter failed")
        return self.obs

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.obs.exit_args = (exc_type, exc)
        self.obs.ended = True
        if self.fail_exit:
            raise RuntimeError("SDK exit failed")
        return False


class FakeLangfuse:
    def __init__(self, fail_enter=False, fail_update=False, fail_exit=False, fail_start=False) -> None:
        self.observations: list[FakeObservation] = []
        self.fail_enter, self.fail_update, self.fail_exit, self.fail_start = (
            fail_enter, fail_update, fail_exit, fail_start,
        )
        self.shut_down = False

    def start_as_current_observation(self, **kwargs):
        obs = FakeObservation(kwargs.get("as_type", "span"), kwargs, self.fail_update)
        self.observations.append(obs)
        return _ContextManager(obs, self.fail_enter, self.fail_exit)

    def start_observation(self, **kwargs):
        if self.fail_start:
            raise RuntimeError("SDK start failed")
        obs = FakeObservation(kwargs.get("as_type", "span"), kwargs, self.fail_update)
        self.observations.append(obs)
        return obs

    def shutdown(self) -> None:
        self.shut_down = True


@pytest.fixture
def fake() -> FakeLangfuse:
    client = FakeLangfuse()
    tracing.use_client(client)
    return client


@pytest.fixture(autouse=True)
def _gateway_hooks_isolated():
    saved_starters, saved_observers = list(gateway._span_starters), list(gateway._observers)
    gateway._span_starters.clear()
    gateway._observers.clear()
    rid.install_request_id_logging()
    yield
    gateway._span_starters[:] = saved_starters
    gateway._observers[:] = saved_observers


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("mail me at anu.g+test@example.co.in please", "mail me at [EMAIL] please"),
        ("call +91 98765 43210 now", "call [PHONE] now"),
        ("call +919876543210 now", "call [PHONE] now"),
        ("mobile 9876543210", "mobile [NUMBER]"),
        ("acct 123456789012", "acct [NUMBER]"),
        ("pan ABCDE1234F ok", "pan [PAN] ok"),
        ("ifsc HDFC0001234 ok", "ifsc [IFSC] ok"),
        ("aadhaar 1234 5678 9012", "aadhaar [ID_NUMBER]"),
        ("card 4111 1111 1111 1111", "card [CARD]"),
        ("card 4111-1111-1111-1111", "card [CARD]"),
        ("card 4111111111111111", "card [CARD]"),
        ("card 4111 1111 1111 1111 expires soon", "card [CARD] expires soon"),   # the space survives
        ("my number is 9876543210.", "my number is [NUMBER]."),                  # so does the full stop
        ("auth Bearer abcdefghijklmnop", "auth Bearer [TOKEN]"),
        ("key gsk_abcdefghijklmnopqrstuvwx", "key [API_KEY]"),
        ("key sk-abcdefghijklmnopqrstuvwx", "key [API_KEY]"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcDEF123_-x", "jwt [TOKEN]"),
        ("aws AKIAABCDEFGHIJKLMNOP", "aws [API_KEY]"),
    ],
)
def test_redact_removes_personal_data_and_secrets(raw, expected):
    assert redact(raw) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Rent is ₹25,000 and food is Rs. 8,500 per month.",
        "Income 1,50,000 and savings 45000 on 2024-11-30.",
        "Allocation: 60% equity, 30% debt, 10% gold.",
        "1000 2000 3000 4001",                      # 16 digits but fails the card checksum
        "खाने पर ₹4,500 खर्च हुए",                   # Hindi text and amounts are untouched
        "",
    ],
)
def test_redact_leaves_ordinary_financial_text_alone(text):
    assert redact(text) == text


def test_redact_handles_non_strings_and_never_raises():
    assert redact(None) == ""
    assert redact(12345) == "12345"
    assert redact({"a": 1}) == "{'a': 1}"


def test_redact_truncates_long_text():
    out = redact("x" * 10_000)

    assert len(out) < 4200
    assert "truncated, 10000 chars total" in out


def test_redact_messages_keeps_roles_and_redacts_content():
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "my email is a@b.com"},
    ]

    assert redact_messages(messages) == [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "my email is [EMAIL]"},
    ]


def test_pictures_in_a_message_are_never_recorded():
    """A bill photo is a whole document: only a placeholder may reach Langfuse, never the base64 data."""
    secret_picture = "data:image/jpeg;base64," + "A" * 5000
    messages = [
        {"role": "system", "content": "Read the bill."},
        {"role": "user", "content": [
            {"type": "text", "text": "Extract it. Mail me at a@b.com"},
            {"type": "image_url", "image_url": {"url": secret_picture}},
            {"type": "something_new", "payload": secret_picture},
        ]},
    ]

    result = redact_messages(messages)

    assert result[0] == {"role": "system", "content": "Read the bill."}
    content = result[1]["content"]
    assert content == "Extract it. Mail me at [EMAIL]\n[image not recorded]\n[unsupported content part]"
    assert "AAAA" not in str(result)


def test_user_hash_is_stable_keyed_and_not_the_id(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "k1")
    first = user_hash(42)

    assert first == user_hash(42)
    assert first != user_hash(43)
    assert first != "42" and len(first) == 16
    monkeypatch.setenv("SECRET_KEY", "k2")
    assert user_hash(42) != first                   # a different key gives a different tag
    assert user_hash(None) is None


# ---------------------------------------------------------------------------
# Client resolution
# ---------------------------------------------------------------------------

def test_no_keys_means_no_client():
    assert tracing.get_client() is None


def test_keys_alone_are_not_enough_when_tracing_is_disabled(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")

    assert tracing.get_client() is None


def test_a_client_is_built_from_the_sdk_when_configured(monkeypatch):
    class StubLangfuse:
        pass

    stub_module = types.ModuleType("langfuse")
    stub_module.Langfuse = StubLangfuse
    monkeypatch.setitem(sys.modules, "langfuse", stub_module)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", "test")      # get_client() sets a default; keep it from leaking

    client = tracing.get_client()

    assert isinstance(client, StubLangfuse)
    assert tracing.get_client() is client           # built once


def test_an_sdk_that_fails_to_start_just_disables_tracing(monkeypatch):
    def boom():
        raise RuntimeError("bad config")

    stub_module = types.ModuleType("langfuse")
    stub_module.Langfuse = boom
    monkeypatch.setitem(sys.modules, "langfuse", stub_module)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")

    assert tracing.get_client() is None


def test_shutdown_flushes_the_client(monkeypatch):
    stub = FakeLangfuse()
    tracing._client, tracing._resolved = stub, True

    tracing.shutdown_tracing()

    assert stub.shut_down is True
    assert tracing._client is None


# ---------------------------------------------------------------------------
# SafeSpan
# ---------------------------------------------------------------------------

def test_safe_span_wraps_a_block_and_records_updates(fake):
    with SafeSpan(fake, "work", metadata={"a": 1}) as span:
        span.update(output="done")

    (obs,) = fake.observations
    assert obs.name == "work" and obs.kwargs["metadata"] == {"a": 1}
    assert obs.updates == [{"output": "done"}]
    assert obs.ended is True


def test_safe_span_never_swallows_the_callers_exception(fake):
    with pytest.raises(ValueError, match="mine"):
        with SafeSpan(fake, "work"):
            raise ValueError("mine")

    assert fake.observations[0].exit_args[0] is ValueError      # the SDK was told it failed


@pytest.mark.parametrize("flags", [{"fail_enter": True}, {"fail_update": True}, {"fail_exit": True}])
def test_safe_span_survives_every_sdk_failure(flags):
    client = FakeLangfuse(**flags)
    ran = []

    with SafeSpan(client, "work") as span:
        span.update(output="x")
        ran.append(True)

    assert ran == [True]


# ---------------------------------------------------------------------------
# LLM generations
# ---------------------------------------------------------------------------

def _record(**overrides) -> gateway.LLMCallRecord:
    base = dict(
        node="budget_explain",
        model="m1",
        messages=[{"role": "user", "content": "hi, I am a@b.com"}],
        params={"temperature": 0.2, "max_tokens": 300, "json_mode": False, "reasoning_effort": None},
    )
    base.update(overrides)
    return gateway.LLMCallRecord(**base)


def test_generation_is_none_when_tracing_is_off():
    assert tracing.start_llm_generation(_record()) is None


def test_generation_starts_with_redacted_input_and_metadata(fake):
    tracing.start_llm_generation(_record())

    (gen,) = fake.observations
    assert gen.kind == "generation"
    assert gen.kwargs["name"] == "budget_explain" and gen.kwargs["model"] == "m1"
    assert gen.kwargs["input"] == [{"role": "user", "content": "hi, I am [EMAIL]"}]
    meta = gen.kwargs["metadata"]
    assert meta["temperature"] == 0.2 and meta["max_tokens"] == 300
    assert "reasoning_effort" not in meta                       # None values are dropped
    assert meta["request_id"] == "-"                            # no request in progress


def test_generation_end_records_usage_output_and_closes(fake):
    end = tracing.start_llm_generation(_record())

    end(_record(
        status="ok", output="Reach me at a@b.com", prompt_tokens=100, completion_tokens=40,
        total_tokens=140, attempts=2, finish_reason="stop", latency_s=1.23456,
    ))

    (gen,) = fake.observations
    done = gen.merged()
    assert done["usage_details"] == {"input": 100, "output": 40, "total": 140}
    assert done["output"] == "Reach me at [EMAIL]"
    assert done["metadata"]["attempts"] == 2
    assert done["metadata"]["finish_reason"] == "stop"
    assert done["metadata"]["latency_s"] == 1.235
    assert "level" not in done
    assert gen.ended is True


def test_failed_calls_are_marked_as_errors_with_a_redacted_message(fake):
    end = tracing.start_llm_generation(_record())

    end(_record(status="http_error", error="Groq HTTP 401: key sk-abcdefghijklmnopqrstuvwx", http_status=401))

    done = fake.observations[0].merged()
    assert done["level"] == "ERROR"
    assert done["status_message"] == "Groq HTTP 401: key [API_KEY]"
    assert "usage_details" not in done
    assert done["metadata"]["http_status"] == 401


def test_content_can_be_switched_off(fake, monkeypatch):
    monkeypatch.setenv("LANGFUSE_CAPTURE_CONTENT", "false")
    end = tracing.start_llm_generation(_record())

    end(_record(status="ok", output="secret answer", prompt_tokens=1, completion_tokens=2, total_tokens=3))

    (gen,) = fake.observations
    assert gen.kwargs["input"] is None
    done = gen.merged()
    assert done["output"] is None
    assert done["metadata"]["output_chars"] == len("secret answer")      # sizes are still useful


def test_the_generation_is_closed_even_when_update_fails():
    client = FakeLangfuse(fail_update=True)
    tracing.use_client(client)
    end = tracing.start_llm_generation(_record())

    with pytest.raises(RuntimeError):
        end(_record(status="ok", output="x"))

    assert client.observations[0].ended is True


def _ok_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    })


@pytest.mark.asyncio
async def test_gateway_opens_the_generation_before_the_call_and_closes_it_after(fake, monkeypatch):
    """The point of the hook: the clock must run around the real request."""
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    gateway.add_span_hook(tracing.start_llm_generation)
    seen_during_call = {}

    def handler(request: httpx.Request) -> httpx.Response:
        (gen,) = fake.observations                          # already exists while the call runs
        seen_during_call["ended"] = gen.ended
        return _ok_response(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await gateway.chat([{"role": "user", "content": "hello"}], model="m1", node="t", client=http)

    (gen,) = fake.observations
    assert seen_during_call == {"ended": False}
    assert gen.ended is True
    assert gen.merged()["usage_details"] == {"input": 11, "output": 7, "total": 18}
    assert gen.kwargs["metadata"]["max_tokens"] == 300       # request settings reach the trace


@pytest.mark.asyncio
async def test_gateway_failures_are_traced_as_errors(fake, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    gateway.add_span_hook(tracing.start_llm_generation)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="bad request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(gateway.LLMHTTPError):
            await gateway.chat([{"role": "user", "content": "x"}], node="t", client=http)

    gen = fake.observations[0]
    assert gen.merged()["level"] == "ERROR" and gen.ended is True


@pytest.mark.asyncio
async def test_a_broken_span_hook_never_breaks_the_llm_call(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    tracing.use_client(FakeLangfuse(fail_start=True))
    gateway.add_span_hook(tracing.start_llm_generation)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_response)) as http:
        result = await gateway.chat([{"role": "user", "content": "x"}], node="t", client=http)

    assert result.text == "hello"


@pytest.mark.asyncio
async def test_hooks_that_decline_are_skipped_and_removal_works(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    ended = []
    gateway.add_span_hook(lambda record: None)                  # declines
    starter = lambda record: (lambda finished: ended.append(finished.status))   # noqa: E731
    gateway.add_span_hook(starter)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_response)) as http:
        await gateway.chat([{"role": "user", "content": "x"}], node="t", client=http)
        gateway.remove_span_hook(starter)
        await gateway.chat([{"role": "user", "content": "x"}], node="t", client=http)

    assert ended == ["ok"]                                      # only the first call was traced


# ---------------------------------------------------------------------------
# Graph nodes
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_async_node_is_wrapped_in_a_span_and_records_degraded(fake):
    async def my_node(state):
        return {"degraded": True, "secret_state": "must not be sent"}

    wrapped = traced_node("budget_explain", my_node)
    result = await wrapped({"anything": 1})

    assert result["degraded"] is True
    (span,) = fake.observations
    assert span.name == "node:budget_explain"
    assert span.merged()["metadata"] == {"node": "budget_explain", "degraded": True}
    assert "must not be sent" not in str(span.updates) + str(span.kwargs)    # state never leaves


def test_sync_node_is_wrapped_too_and_stays_sync(fake):
    import inspect

    def my_node(state):
        return {"x": 1}

    wrapped = traced_node("plan_persist", my_node)

    assert not inspect.iscoroutinefunction(wrapped)
    assert wrapped({}) == {"x": 1}
    assert fake.observations[0].merged()["metadata"] == {"node": "plan_persist"}   # no 'degraded' key


def test_wrapping_preserves_the_function_identity_langgraph_inspects():
    import inspect

    async def my_node(state: dict) -> dict:
        return state

    wrapped = traced_node("n", my_node)

    assert inspect.iscoroutinefunction(wrapped)
    assert wrapped.__name__ == "my_node"
    assert list(inspect.signature(wrapped).parameters) == ["state"]


@pytest.mark.asyncio
async def test_without_a_client_the_node_runs_untouched():
    async def my_node(state):
        return {"ok": True}

    assert await traced_node("n", my_node)({}) == {"ok": True}


@pytest.mark.asyncio
async def test_node_errors_propagate_and_mark_the_span(fake):
    async def my_node(state):
        raise ValueError("node bug")

    with pytest.raises(ValueError, match="node bug"):
        await traced_node("n", my_node)({})

    assert fake.observations[0].exit_args[0] is ValueError


@pytest.mark.asyncio
async def test_a_failing_sdk_never_breaks_a_node():
    tracing.use_client(FakeLangfuse(fail_enter=True, fail_update=True, fail_exit=True))

    async def my_node(state):
        return {"degraded": False}

    assert await traced_node("n", my_node)({}) == {"degraded": False}


# ---------------------------------------------------------------------------
# Request root span
# ---------------------------------------------------------------------------

def make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(TracingMiddleware)
    app.add_middleware(RequestIdMiddleware)                 # outermost, like app/main.py

    @app.get("/plans/{plan_id}")
    async def get_plan(plan_id: int, request: Request):
        request.state.user_id = 7                           # what get_current_user does
        return {"id": plan_id}

    @app.get("/plans/{plan_id}/boom")
    async def boom(plan_id: int):
        raise RuntimeError("kaboom")

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/bills/{bill_id}")
    async def poll_bill(bill_id: int):
        return {"id": bill_id}

    @app.post("/bills/upload")
    async def upload_bill():
        return {"ok": True}

    return app


def http(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t")


@pytest.mark.asyncio
async def test_traced_request_gets_a_root_span_with_route_status_user_and_request_id(fake, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "k")
    async with http(make_app()) as client:
        response = await client.get("/plans/17", headers={"X-Request-ID": "client-req-0001"})

    assert response.status_code == 200
    (span,) = fake.observations
    assert span.name == "GET /plans/{id}"                   # numeric ids collapsed
    assert span.kwargs["input"] == {"method": "GET", "path": "/plans/{id}"}
    done = span.merged()
    assert done["output"] == {"status": 200}
    assert done["metadata"]["route"] == "/plans/{plan_id}"
    assert done["metadata"]["request_id"] == "client-req-0001"
    assert done["metadata"]["user_hash"] == user_hash(7)
    assert "7" != done["metadata"]["user_hash"]
    assert span.ended is True


@pytest.mark.asyncio
async def test_untraced_routes_and_preflights_create_no_span(fake):
    async with http(make_app()) as client:
        await client.get("/health")
        await client.options("/plans/1")

    assert fake.observations == []


@pytest.mark.asyncio
async def test_polling_a_bill_is_not_traced_but_uploading_one_is(fake):
    """The page polls GET /bills/{id} every 2.5 s: that must not create a trace each time."""
    async with http(make_app()) as client:
        for _ in range(5):
            assert (await client.get("/bills/7")).status_code == 200
        assert fake.observations == []

        assert (await client.post("/bills/upload")).status_code == 200

    assert [span.name for span in fake.observations] == ["POST /bills/upload"]


@pytest.mark.asyncio
async def test_without_a_client_requests_pass_straight_through():
    async with http(make_app()) as client:
        response = await client.get("/plans/1")

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_a_crashing_request_is_marked_as_an_error(fake):
    async with http(make_app()) as client:
        response = await client.get("/plans/3/boom")

    assert response.status_code == 500
    done = fake.observations[0].merged()
    assert done["level"] == "ERROR" and done["output"] == {"status": 500}


@pytest.mark.asyncio
async def test_a_failing_sdk_never_breaks_a_request():
    tracing.use_client(FakeLangfuse(fail_enter=True, fail_update=True, fail_exit=True))
    async with http(make_app()) as client:
        response = await client.get("/plans/1")

    assert response.status_code == 200 and response.json() == {"id": 1}


def test_collapse_ids():
    assert tracing._collapse_ids("/plans/17") == "/plans/{id}"
    assert tracing._collapse_ids("/plans/17/steps/3") == "/plans/{id}/steps/{id}"
    assert tracing._collapse_ids("/rag/documents") == "/rag/documents"
    assert tracing._collapse_ids("/executions/123e4567-e89b-12d3-a456-426614174000") == "/executions/{id}"

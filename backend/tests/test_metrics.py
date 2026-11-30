"""Tests for app/observability/metrics.py (no network, no real app startup).

Prometheus counters are process-wide and never reset, so every test reads a value
before and after and asserts on the *difference*, and uses its own label values.
"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.llm import gateway
from app.observability import metrics


def sample(name: str, **labels) -> float:
    """Current value of one time series (0 if it does not exist yet)."""
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.fixture(autouse=True)
def _isolate_observers():
    saved = list(gateway._observers)
    gateway._observers.clear()
    yield
    gateway._observers[:] = saved


@pytest.fixture
def client() -> TestClient:
    """A tiny app wired the same way as app/main.py: the middleware plus the router."""
    app = FastAPI()
    app.middleware("http")(metrics.metrics_middleware)
    app.include_router(metrics.router)

    @app.get("/items/{item_id}")
    async def get_item(item_id: int):
        return {"id": item_id}

    @app.get("/boom")
    async def boom():
        raise RuntimeError("kaboom")

    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# HTTP middleware
# ---------------------------------------------------------------------------

def test_requests_are_counted_by_route_template_not_raw_path(client):
    labels = dict(method="GET", route="/items/{item_id}", status="200")
    before = sample("vaultai_http_requests_total", **labels)

    assert client.get("/items/1").status_code == 200
    assert client.get("/items/2").status_code == 200

    assert sample("vaultai_http_requests_total", **labels) == before + 2
    # the raw paths must not have become labels
    assert sample("vaultai_http_requests_total", method="GET", route="/items/1", status="200") == 0


def test_latency_histogram_observes_each_request(client):
    labels = dict(method="GET", route="/items/{item_id}")
    before = sample("vaultai_http_request_duration_seconds_count", **labels)

    client.get("/items/3")

    assert sample("vaultai_http_request_duration_seconds_count", **labels) == before + 1


def test_unknown_paths_share_one_unmatched_label(client):
    labels = dict(method="GET", route="unmatched", status="404")
    before = sample("vaultai_http_requests_total", **labels)

    client.get("/no-such-page")
    client.get("/another-missing-page")

    assert sample("vaultai_http_requests_total", **labels) == before + 2


def test_validation_errors_are_recorded_with_their_status(client):
    labels = dict(method="GET", route="/items/{item_id}", status="422")
    before = sample("vaultai_http_requests_total", **labels)

    assert client.get("/items/not-a-number").status_code == 422

    assert sample("vaultai_http_requests_total", **labels) == before + 1


def test_unhandled_exception_is_recorded_as_500(client):
    labels = dict(method="GET", route="/boom", status="500")
    before = sample("vaultai_http_requests_total", **labels)

    assert client.get("/boom").status_code == 500

    assert sample("vaultai_http_requests_total", **labels) == before + 1


def test_in_progress_gauge_returns_to_its_starting_value(client):
    before = sample("vaultai_http_requests_in_progress")

    client.get("/items/4")
    client.get("/boom")

    assert sample("vaultai_http_requests_in_progress") == before


def test_scraping_metrics_is_not_itself_measured(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "t")
    labels = dict(method="GET", route="/metrics", status="200")
    before = sample("vaultai_http_requests_total", **labels)

    assert client.get("/metrics", headers={"Authorization": "Bearer t"}).status_code == 200

    assert sample("vaultai_http_requests_total", **labels) == before


def test_a_metrics_failure_never_breaks_the_request(client, monkeypatch):
    class Exploding:
        def labels(self, *a, **k):
            raise RuntimeError("metrics are broken")

    monkeypatch.setattr(metrics, "HTTP_REQUESTS", Exploding())

    response = client.get("/items/5")

    assert response.status_code == 200
    assert response.json() == {"id": 5}


# ---------------------------------------------------------------------------
# /metrics endpoint auth
# ---------------------------------------------------------------------------

def test_metrics_is_off_when_no_token_is_configured(client, monkeypatch):
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    assert client.get("/metrics").status_code == 404
    # even a "Bearer " header must not open it
    assert client.get("/metrics", headers={"Authorization": "Bearer "}).status_code == 404


def test_metrics_blank_token_counts_as_not_configured(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "   ")
    assert client.get("/metrics").status_code == 404


@pytest.mark.parametrize(
    "header",
    # The last one is raw non-ASCII bytes: httpx will not send a non-ASCII str header, but a
    # real client can. It must be a clean 401, not a crash inside the token comparison.
    [None, "", "Bearer", "Bearer wrong", "Basic secret", "secret", "Bearer s\xc3\xa9cret".encode("latin-1")],
)
def test_metrics_rejects_missing_or_wrong_credentials(client, monkeypatch, header):
    monkeypatch.setenv("METRICS_TOKEN", "secret")
    headers = {"Authorization": header} if header is not None else {}

    response = client.get("/metrics", headers=headers)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_metrics_serves_prometheus_text_with_the_right_token(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "secret")
    client.get("/items/6")

    response = client.get("/metrics", headers={"Authorization": "Bearer secret"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "vaultai_http_requests_total" in response.text
    assert "vaultai_llm_requests_total" in response.text or "# HELP vaultai_llm_requests_total" in response.text


def test_bearer_scheme_is_case_insensitive(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "secret")
    assert client.get("/metrics", headers={"Authorization": "bearer secret"}).status_code == 200


# ---------------------------------------------------------------------------
# LLM observer
# ---------------------------------------------------------------------------

def _record(**overrides) -> gateway.LLMCallRecord:
    base = dict(
        node="n_default", model="m_default", status="ok", latency_s=1.5, attempts=1,
        prompt_tokens=100, completion_tokens=40, total_tokens=140, finish_reason="stop",
    )
    base.update(overrides)
    return gateway.LLMCallRecord(**base)


def test_successful_call_updates_every_llm_metric():
    n, m = "n_success", "m_success"
    req = dict(node=n, model=m, status="ok")
    before_req = sample("vaultai_llm_requests_total", **req)
    before_lat = sample("vaultai_llm_latency_seconds_count", node=n, model=m)

    metrics.record_llm_call(_record(node=n, model=m))

    assert sample("vaultai_llm_requests_total", **req) == before_req + 1
    assert sample("vaultai_llm_latency_seconds_count", node=n, model=m) == before_lat + 1
    assert sample("vaultai_llm_latency_seconds_sum", node=n, model=m) == pytest.approx(1.5)
    assert sample("vaultai_llm_tokens_total", node=n, model=m, kind="prompt") == 100
    assert sample("vaultai_llm_tokens_total", node=n, model=m, kind="completion") == 40
    assert sample("vaultai_llm_finish_total", node=n, model=m, reason="stop") == 1
    assert sample("vaultai_llm_retries_total", node=n, model=m) == 0   # single attempt


def test_failed_call_is_counted_but_has_no_tokens_or_finish_reason():
    n, m = "n_fail", "m_fail"

    metrics.record_llm_call(_record(
        node=n, model=m, status="timeout", prompt_tokens=None, completion_tokens=None,
        total_tokens=None, finish_reason=None,
    ))

    assert sample("vaultai_llm_requests_total", node=n, model=m, status="timeout") == 1
    assert sample("vaultai_llm_requests_total", node=n, model=m, status="ok") == 0
    assert sample("vaultai_llm_tokens_total", node=n, model=m, kind="prompt") == 0
    assert sample("vaultai_llm_tokens_total", node=n, model=m, kind="completion") == 0


def test_an_empty_completion_does_not_count_as_a_finished_answer():
    """status=bad_response with finish=length (the gpt-oss bug) must not hide in the 'ok' series."""
    n, m = "n_empty", "m_empty"

    metrics.record_llm_call(_record(node=n, model=m, status="bad_response", finish_reason="length"))

    assert sample("vaultai_llm_requests_total", node=n, model=m, status="bad_response") == 1
    assert sample("vaultai_llm_finish_total", node=n, model=m, reason="length") == 0


def test_length_finish_on_an_ok_call_is_visible():
    n, m = "n_length", "m_length"

    metrics.record_llm_call(_record(node=n, model=m, finish_reason="length"))

    assert sample("vaultai_llm_finish_total", node=n, model=m, reason="length") == 1


def test_retries_are_attempts_minus_one():
    n, m = "n_retry", "m_retry"

    metrics.record_llm_call(_record(node=n, model=m, attempts=3))

    assert sample("vaultai_llm_retries_total", node=n, model=m) == 2


def test_install_is_idempotent():
    metrics.install_llm_metrics()
    metrics.install_llm_metrics()

    assert gateway._observers.count(metrics.record_llm_call) == 1


@pytest.mark.asyncio
async def test_a_real_gateway_call_reaches_the_metrics(monkeypatch):
    """End to end: chat() -> observer -> Prometheus, with the network mocked."""
    n, m = "n_e2e", "m_e2e"
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    metrics.install_llm_metrics()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await gateway.chat(
            [{"role": "user", "content": "hello"}], model=m, node=n, client=http,
        )

    assert sample("vaultai_llm_requests_total", node=n, model=m, status="ok") == 1
    assert sample("vaultai_llm_tokens_total", node=n, model=m, kind="prompt") == 11
    assert sample("vaultai_llm_tokens_total", node=n, model=m, kind="completion") == 7

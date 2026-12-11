"""Prometheus metrics for VaultAI.

What lives here
  * HTTP metrics     - one middleware measures every request.
  * LLM metrics      - one gateway observer measures every Groq call.
  * `/metrics` route - Prometheus scrapes this; protected by METRICS_TOKEN.

Rules that keep this safe and cheap
  * Labels must have a small, fixed set of values. Never put a user id, an email, a
    raw URL path or any free text in a label: every new value creates a new time series.
    HTTP uses the route *template* ("/expenses/{expense_id}"), not the real path.
  * Metrics never change what a request does. Recording is wrapped so a bug here
    cannot break an API call.
  * One process only: the default registry is per-process. The Dockerfile runs a
    single uvicorn worker, so this is correct. With several workers you would need
    prometheus_client's multiprocess mode.
"""
from __future__ import annotations

import hmac
import logging
import os
import time

from fastapi import APIRouter, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from app.llm import gateway

logger = logging.getLogger("vaultai.metrics")

# ---------------------------------------------------------------------------
# Metric definitions
# ---------------------------------------------------------------------------

# Buckets are upper bounds in seconds. API calls are mostly fast; LLM calls are slow.
_HTTP_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
_LLM_BUCKETS = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0, 120.0)

HTTP_REQUESTS = Counter(
    "vaultai_http_requests_total",
    "HTTP requests handled, by method, route template and status code.",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "vaultai_http_request_duration_seconds",
    "HTTP request duration in seconds, by method and route template.",
    ["method", "route"],
    buckets=_HTTP_BUCKETS,
)
HTTP_IN_PROGRESS = Gauge(
    "vaultai_http_requests_in_progress",
    "HTTP requests currently being handled.",
)

LLM_REQUESTS = Counter(
    "vaultai_llm_requests_total",
    "LLM calls finished, by node, model and outcome "
    "(ok, config_error, timeout, http_error, connection_error, bad_response, error).",
    ["node", "model", "status"],
)
LLM_LATENCY = Histogram(
    "vaultai_llm_latency_seconds",
    "LLM call duration in seconds, retries included.",
    ["node", "model"],
    buckets=_LLM_BUCKETS,
)
LLM_TOKENS = Counter(
    "vaultai_llm_tokens_total",
    "Tokens used by LLM calls. kind is 'prompt' or 'completion'.",
    ["node", "model", "kind"],
)
LLM_RETRIES = Counter(
    "vaultai_llm_retries_total",
    "Extra attempts beyond the first, caused by 429/5xx/connection errors.",
    ["node", "model"],
)
LLM_FINISH = Counter(
    "vaultai_llm_finish_total",
    "How successful LLM calls ended. 'length' means the answer hit max_tokens "
    "(for reasoning models it usually means an empty or cut-off answer).",
    ["node", "model", "reason"],
)

BILLS_PROCESSED = Counter(
    "vaultai_bills_total",
    "Uploaded bills finished processing, by outcome (ready, failed) and how the bill was read "
    "(pdf_text = the PDF's own text, vision = a vision model read the pictures, "
    "none = it failed before the file was read).",
    ["outcome", "source"],
)
BILL_PROCESSING_SECONDS = Histogram(
    "vaultai_bill_processing_seconds",
    "Time from the end of the upload request to a finished draft (reading the file plus the LLM call).",
    ["source"],
    buckets=(0.5, 1, 2, 4, 8, 15, 30, 60, 120),
)

STT_REQUESTS = Counter(
    "vaultai_stt_total",
    "Speech-to-text requests that reached the transcription service, by outcome (ok, failed). "
    "Uploads rejected before that (wrong type, too big, empty) are not counted.",
    ["outcome"],
)
STT_SECONDS = Histogram(
    "vaultai_stt_seconds",
    "Time spent waiting for the transcription service.",
    buckets=(0.25, 0.5, 1, 2, 4, 8, 15, 30),
)
STT_AUDIO_SECONDS = Counter(
    "vaultai_stt_audio_seconds_total",
    "Seconds of speech sent for transcription (compare with the provider's audio-seconds-per-hour limit).",
)

CATEGORY_SUGGESTIONS = Counter(
    "vaultai_category_suggestions_total",
    "Category suggestions (V8, app/ml/category_model.py), by the model that answered and its role "
    "(primary, fallback, last_resort = the keyword map).",
    ["model", "role"],
)
CATEGORY_SECONDS = Histogram(
    "vaultai_category_seconds",
    "Time one model took to suggest a category (loading a local model the first time included).",
    ["model"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 15),
)
CATEGORY_SHADOW = Counter(
    "vaultai_category_shadow_total",
    "Shadow mode: the shadow model's answer compared with the one the user was shown (agree = yes/no), "
    "or error when the shadow model failed.",
    ["shadow", "agree"],
)

CACHE_REQUESTS = Counter(
    "vaultai_cache_total",
    "Cache lookups, by cache name and result (hit or miss).",
    ["cache", "result"],
)
RATELIMIT_BLOCKED = Counter(
    "vaultai_ratelimit_blocked_total",
    "Requests rejected with 429, by limiter (the route template).",
    ["limiter"],
)
MCP_CALLS = Counter(
    "vaultai_mcp_calls_total",
    "MCP tool calls, by tool and status (ok, error, denied, rate_limited).",
    ["tool", "status"],
)
REDIS_ERRORS = Counter(
    "vaultai_redis_errors_total",
    "Failed Redis operations, by component. Each one means a fallback to in-memory.",
    ["component"],
)
REDIS_DEGRADED = Gauge(
    "vaultai_redis_degraded",
    "1 while Redis is configured but unreachable (callers are using in-memory fallbacks), else 0.",
)

# ---------------------------------------------------------------------------
# HTTP middleware
# ---------------------------------------------------------------------------

_METRICS_PATH = "/metrics"


def _route_template(request: Request) -> str:
    """The matched route's path template, or 'unmatched' (404s, scanners, typos).

    Using the template keeps cardinality bounded: /expenses/17 and /expenses/18
    are both '/expenses/{expense_id}'.
    """
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unmatched"


async def metrics_middleware(request: Request, call_next):
    """Count and time every request. Register with `app.middleware("http")(...)`."""
    if request.url.path == _METRICS_PATH:       # do not measure Prometheus scraping itself
        return await call_next(request)

    HTTP_IN_PROGRESS.inc()
    started = time.perf_counter()
    status = 500                                # if call_next raises, the client sees a 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        HTTP_IN_PROGRESS.dec()
        try:
            route = _route_template(request)
            HTTP_REQUESTS.labels(request.method, route, str(status)).inc()
            HTTP_LATENCY.labels(request.method, route).observe(time.perf_counter() - started)
        except Exception:                       # metrics must never break a request
            logger.warning("failed to record HTTP metrics", exc_info=True)


# ---------------------------------------------------------------------------
# LLM gateway observer
# ---------------------------------------------------------------------------

def record_llm_call(record: gateway.LLMCallRecord) -> None:
    """Gateway observer: turn one finished LLM call into metric updates."""
    node, model = record.node, record.model
    LLM_REQUESTS.labels(node, model, record.status).inc()
    LLM_LATENCY.labels(node, model).observe(record.latency_s)

    if record.prompt_tokens:
        LLM_TOKENS.labels(node, model, "prompt").inc(record.prompt_tokens)
    if record.completion_tokens:
        LLM_TOKENS.labels(node, model, "completion").inc(record.completion_tokens)
    if record.attempts > 1:
        LLM_RETRIES.labels(node, model).inc(record.attempts - 1)
    if record.status == "ok" and record.finish_reason:
        LLM_FINISH.labels(node, model, record.finish_reason).inc()


def install_llm_metrics() -> None:
    """Attach `record_llm_call` to the gateway. Safe to call more than once."""
    gateway.add_observer(record_llm_call)


# ---------------------------------------------------------------------------
# /metrics endpoint
# ---------------------------------------------------------------------------

router = APIRouter()


@router.get(_METRICS_PATH, include_in_schema=False)
async def metrics(request: Request) -> Response:
    """Prometheus text exposition.

    * METRICS_TOKEN unset -> 404 (the endpoint is off; nothing leaks by default).
    * METRICS_TOKEN set   -> needs `Authorization: Bearer <token>`, else 401.
    """
    expected = os.getenv("METRICS_TOKEN", "").strip()
    if not expected:
        return Response(status_code=404)

    header = request.headers.get("authorization", "")
    scheme, _, supplied = header.partition(" ")
    # compare bytes: compare_digest raises TypeError on non-ASCII str
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        supplied.strip().encode(), expected.encode()
    ):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})

    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

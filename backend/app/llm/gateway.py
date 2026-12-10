"""
VaultAI - llm/gateway.py
========================
The single place where VaultAI talks to the LLM provider (Groq's OpenAI-compatible API).

Why one gateway?
  Before this file, four call sites each built their own HTTP request, timeout and error
  handling (llm/client.py twice, and the budget / goal / invest explain nodes). Metrics,
  tracing, retries and model changes now live in one spot instead of four.

What it gives callers
  chat(messages, ...)         -> LLMResult   (text + token usage + latency)
  chat_stream(messages, ...)  -> async iterator of text chunks
  Typed errors, all subclasses of LLMError:
      LLMConfigError      API key missing (also a ValueError, like the old client)
      LLMTimeoutError     request timed out (never retried: callers have their own budget)
      LLMHTTPError        non-2xx answer (.status_code, .body); 429 and 5xx are retried first
      LLMConnectionError  network failure; retried first
      LLMResponseError    reply was not valid completion JSON, or the completion was empty

Observability hooks (used later in V4 by Prometheus and Langfuse)
  add_observer(fn) registers fn(record: LLMCallRecord). It is called once per call, whether the
  call succeeded or failed. Observers must never be able to break an LLM call, so any exception
  they raise is logged and swallowed. A record carries the messages and output text, so an
  observer that sends data to an external service MUST redact it first.

Testing
  Pass client=httpx.AsyncClient(transport=httpx.MockTransport(handler)) to chat() so no real
  network call is made.

Evals (record / replay)
  with use_transport(transport): ...  makes every chat()/chat_stream() call that was not given
  its own client go through `transport`, without changing any call site. evals/recording.py uses
  it to save real replies (record) and to answer from those saved replies with no network and no
  API key (replay). A transport with `needs_api_key = False` lets calls run without GROQ_API_KEY.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable, Iterator, Optional

import httpx

logger = logging.getLogger("vaultai.llm")

__all__ = [
    "GROQ_BASE_URL",
    "CHAT_COMPLETIONS_URL",
    "DEFAULT_MODEL",
    "DEFAULT_TIMEOUT_S",
    "DEFAULT_MAX_RETRIES",
    "LLMError",
    "LLMConfigError",
    "LLMTimeoutError",
    "LLMHTTPError",
    "LLMConnectionError",
    "LLMResponseError",
    "LLMResult",
    "LLMCallRecord",
    "chat",
    "chat_stream",
    "add_observer",
    "remove_observer",
    "use_transport",
]

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
CHAT_COMPLETIONS_URL = f"{GROQ_BASE_URL}/chat/completions"

# Override with LLM_DEFAULT_MODEL in the environment to try another model without a code change.
# (The old default, llama-3.1-8b-instant, was shut down by Groq on 2026-08-16.)
DEFAULT_MODEL = os.getenv("LLM_DEFAULT_MODEL") or "openai/gpt-oss-20b"

# Reasoning models (e.g. openai/gpt-oss-20b) think silently before answering, and that thinking
# can use up max_tokens so the visible answer comes back empty. LLM_REASONING_EFFORT=low|medium|high
# limits it. For other models leave it unset: they reject the parameter.
_DEFAULT_REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT") or None

# Models that need an effort setting to answer within a small max_tokens. For these we send
# "low" automatically unless the caller or LLM_REASONING_EFFORT says otherwise.
_REASONING_MODEL_PREFIXES = ("openai/gpt-oss",)


def _effective_effort(model: str, explicit: Optional[str] = None) -> Optional[str]:
    """The reasoning_effort to send: explicit > LLM_REASONING_EFFORT > 'low' for gpt-oss > nothing."""
    effort = explicit or _DEFAULT_REASONING_EFFORT
    if effort:
        return effort
    return "low" if model.startswith(_REASONING_MODEL_PREFIXES) else None

DEFAULT_TIMEOUT_S = 15.0
DEFAULT_MAX_RETRIES = 2          # retries after the first attempt, so at most 3 attempts

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_RETRY_BASE_DELAY_S = 0.5        # 0.5s, then 1.0s, ...
_RETRY_MAX_DELAY_S = 5.0
_MAX_ERROR_BODY_CHARS = 500


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class LLMError(Exception):
    """Base class for every error raised by the gateway."""

    status = "error"             # value reported to observers


class LLMConfigError(LLMError, ValueError):
    """The provider API key is not configured."""

    status = "config_error"


class LLMTimeoutError(LLMError):
    """The provider did not answer within the timeout."""

    status = "timeout"


class LLMHTTPError(LLMError):
    """The provider answered with a non-2xx status."""

    status = "http_error"

    def __init__(self, status_code: int, body: str):
        super().__init__(f"Groq HTTP {status_code}: {body}")
        self.status_code = status_code
        self.body = body


class LLMConnectionError(LLMError):
    """A network-level failure (DNS, connection reset, ...)."""

    status = "connection_error"


class LLMResponseError(LLMError):
    """The provider answered 2xx but the body was not a valid chat completion."""

    status = "bad_response"


# ---------------------------------------------------------------------------
# Result and observer record
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LLMResult:
    """A successful completion. `text` is returned exactly as the model produced it."""

    text: str
    model: str
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]
    total_tokens: Optional[int]
    latency_s: float
    attempts: int
    finish_reason: Optional[str] = None   # "stop" = finished normally, "length" = hit max_tokens


@dataclass
class LLMCallRecord:
    """One finished call (success or failure), handed to every registered observer."""

    node: str
    model: str
    status: str = "ok"           # ok | config_error | timeout | http_error | connection_error | bad_response | error
    latency_s: float = 0.0
    attempts: int = 0
    http_status: Optional[int] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    finish_reason: Optional[str] = None
    streamed: bool = False
    error: Optional[str] = None
    # Content: observers that export these off-box must redact them first.
    messages: list[dict] = field(default_factory=list)
    output: Optional[str] = None
    # Request settings (temperature, max_tokens, json_mode, reasoning_effort), for tracing.
    params: dict = field(default_factory=dict)
    # Filled by _start_spans(): the "end" callbacks of the span hooks that started a span.
    span_enders: list = field(default_factory=list, repr=False, compare=False)


Observer = Callable[[LLMCallRecord], None]
_observers: list[Observer] = []

# Span hooks run at BOTH ends of a call (observers only run at the end). A tracer needs the
# start so that its clock runs around the real call. A hook is a function
#     starter(record) -> ender | None
# called before the request is sent; `ender(record)` is called with the finished record.
SpanStarter = Callable[[LLMCallRecord], Optional[Callable[[LLMCallRecord], None]]]
_span_starters: list[SpanStarter] = []


def add_span_hook(starter: SpanStarter) -> None:
    """Register a function that may start a span (e.g. a Langfuse generation) per LLM call."""
    if starter not in _span_starters:
        _span_starters.append(starter)


def remove_span_hook(starter: SpanStarter) -> None:
    if starter in _span_starters:
        _span_starters.remove(starter)


def _start_spans(record: LLMCallRecord) -> None:
    for starter in list(_span_starters):
        try:
            ender = starter(record)
        except Exception:                                   # tracing must never break a call
            logger.warning("LLM span hook %r failed to start", starter, exc_info=True)
            continue
        if ender is not None:
            record.span_enders.append(ender)


def _end_spans(record: LLMCallRecord) -> None:
    for ender in record.span_enders:
        try:
            ender(record)
        except Exception:
            logger.warning("LLM span hook %r failed to end", ender, exc_info=True)
    record.span_enders.clear()


def add_observer(observer: Observer) -> None:
    """Register a function called with an LLMCallRecord after every LLM call."""
    if observer not in _observers:
        _observers.append(observer)


def remove_observer(observer: Observer) -> None:
    if observer in _observers:
        _observers.remove(observer)


def _notify(record: LLMCallRecord) -> None:
    for observer in list(_observers):
        try:
            observer(record)
        except Exception:                                   # observers must never break a call
            logger.warning("LLM observer %r failed", observer, exc_info=True)


def _finish(record: LLMCallRecord, started: float) -> None:
    record.latency_s = time.perf_counter() - started
    logger.info(
        "llm call node=%s model=%s status=%s attempts=%d latency=%.2fs tokens=%s/%s finish=%s http=%s",
        record.node, record.model, record.status, record.attempts, record.latency_s,
        record.prompt_tokens, record.completion_tokens, record.finish_reason, record.http_status,
    )
    _end_spans(record)
    _notify(record)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

async def _sleep(delay_s: float) -> None:
    """Indirection so tests can replace sleeping with a no-op."""
    await asyncio.sleep(delay_s)


# Set only by use_transport() (evals). A ContextVar, so concurrent tasks cannot see each other's.
_transport_override: ContextVar[Optional[httpx.AsyncBaseTransport]] = ContextVar(
    "llm_transport_override", default=None
)


@contextmanager
def use_transport(transport: httpx.AsyncBaseTransport) -> Iterator[None]:
    """Send every LLM call made inside this block through `transport` (record/replay in evals)."""
    token = _transport_override.set(transport)
    try:
        yield
    finally:
        _transport_override.reset(token)


def _get_api_key() -> str:
    key = os.getenv("GROQ_API_KEY", "").strip()
    if not key:
        override = _transport_override.get()
        if override is not None and getattr(override, "needs_api_key", True) is False:
            return "replay-no-key"                          # never leaves the process: replay has no network
        raise LLMConfigError("GROQ_API_KEY not configured")
    return key


def _build_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}


def _build_payload(
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool = False,
    stream: bool = False,
    reasoning_effort: Optional[str] = None,
) -> dict:
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    effort = _effective_effort(model, reasoning_effort)
    if effort:
        payload["reasoning_effort"] = effort
    if json_mode:
        # The prompt itself must also ask for JSON, or the provider rejects the request.
        payload["response_format"] = {"type": "json_object"}
    if stream:
        payload["stream"] = True
    return payload


@asynccontextmanager
async def _open_client(client: Optional[httpx.AsyncClient], timeout_s: float):
    """Use the caller's client if given (tests), otherwise a short-lived one (through the
    use_transport() override when an eval has set one)."""
    if client is not None:
        yield client
        return
    override = _transport_override.get()
    if override is not None:
        async with httpx.AsyncClient(transport=override, timeout=timeout_s, follow_redirects=True) as owned:
            yield owned
        return
    async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=True) as owned:
        yield owned


def _safe_body(response: httpx.Response) -> str:
    try:
        return response.text[:_MAX_ERROR_BODY_CHARS]
    except Exception:
        return "(could not read response body)"


def _retry_after(exc: Exception) -> Optional[str]:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            return exc.response.headers.get("retry-after")
        except Exception:
            return None
    return None


def _retry_delay(attempt: int, retry_after: Optional[str]) -> float:
    if retry_after:
        try:
            return min(float(retry_after), _RETRY_MAX_DELAY_S)
        except ValueError:
            pass
    return min(_RETRY_BASE_DELAY_S * (2 ** attempt), _RETRY_MAX_DELAY_S)


def _translate(exc: Exception, timeout_s: float) -> LLMError:
    """Map an httpx exception to the gateway's own error types."""
    if isinstance(exc, httpx.TimeoutException):
        return LLMTimeoutError(f"Groq timed out after {timeout_s:g}s")
    if isinstance(exc, httpx.HTTPStatusError):
        return LLMHTTPError(exc.response.status_code, _safe_body(exc.response))
    if isinstance(exc, httpx.TransportError):
        return LLMConnectionError(f"Groq connection failed: {type(exc).__name__}: {exc}")
    return LLMError(f"Groq call failed: {type(exc).__name__}: {exc}")


def _is_retryable(error: LLMError) -> bool:
    if isinstance(error, LLMConnectionError):
        return True
    return isinstance(error, LLMHTTPError) and error.status_code in _RETRYABLE_STATUS


def _as_int(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_completion(data) -> tuple[str, dict, Optional[str]]:
    """Return (text, usage, finish_reason) from a chat-completion body."""
    try:
        choice = data["choices"][0]
        text = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMResponseError("Groq returned an unexpected response: missing choices[0].message.content") from exc
    if not isinstance(text, str):
        raise LLMResponseError("Groq returned an unexpected response: content is not text")
    usage = data.get("usage") if isinstance(data, dict) else None
    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
    return text, usage if isinstance(usage, dict) else {}, finish_reason if isinstance(finish_reason, str) else None


async def _post_with_retries(
    http: httpx.AsyncClient,
    payload: dict,
    headers: dict,
    timeout_s: float,
    max_retries: int,
    record: LLMCallRecord,
) -> dict:
    for attempt in range(max_retries + 1):
        record.attempts = attempt + 1
        try:
            response = await http.post(
                CHAT_COMPLETIONS_URL, headers=headers, json=payload, timeout=timeout_s
            )
            response.raise_for_status()
            return response.json()

        except httpx.TimeoutException as exc:               # checked first: it is also a TransportError
            raise _translate(exc, timeout_s) from exc

        except (httpx.HTTPStatusError, httpx.TransportError) as exc:
            error = _translate(exc, timeout_s)
            if isinstance(error, LLMHTTPError):
                record.http_status = error.status_code
            if attempt < max_retries and _is_retryable(error):
                delay = _retry_delay(attempt, _retry_after(exc))
                logger.warning(
                    "llm retry node=%s attempt=%d/%d in %.1fs: %s",
                    record.node, attempt + 1, max_retries + 1, delay, error,
                )
                await _sleep(delay)
                continue
            raise error from exc

        except ValueError as exc:                           # response body was not valid JSON
            raise LLMResponseError(f"Groq returned an unexpected response: {exc}") from exc

    raise LLMError("retry loop ended unexpectedly")         # unreachable, keeps type checkers happy


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def chat(
    messages: list[dict],
    *,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.2,
    max_tokens: int = 300,
    json_mode: bool = False,
    reasoning_effort: Optional[str] = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    node: str = "unknown",
    prompt_version: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> LLMResult:
    """
    Send a chat completion request and return the full reply.

    Args:
        messages:    OpenAI-style list, e.g. [{"role": "system", ...}, {"role": "user", ...}].
        model:       Provider model id.
        temperature: Sampling temperature (0.2 for the explain nodes, 0.7 for insights).
        max_tokens:  Cap on generated tokens.
        json_mode:   Ask the provider for a JSON object (your prompt must mention JSON).
        reasoning_effort: "low" | "medium" | "high" for reasoning models such as gpt-oss.
                     Defaults to the LLM_REASONING_EFFORT environment variable, else not sent.
        timeout_s:   Per-attempt timeout. Timeouts are not retried.
        max_retries: Extra attempts for 429 / 5xx / connection errors.
        node:        Short label for logs and metrics, e.g. "budget_explain".
        prompt_version: Version of the prompt used (app/prompts/*.VERSION). Not sent to the
                     provider; recorded on the observer record and the Langfuse trace.
        client:      Optional httpx client (tests inject a MockTransport one).

    Raises:
        LLMConfigError, LLMTimeoutError, LLMHTTPError, LLMConnectionError, LLMResponseError.
        An empty completion (no visible text) is an LLMResponseError too, so callers fall back
        instead of showing a blank answer.
        ValueError if `messages` is empty (a programming error, not an LLM failure).
    """
    if not messages:
        raise ValueError("messages must not be empty")

    started = time.perf_counter()
    record = LLMCallRecord(node=node, model=model, messages=messages)
    record.params = {
        "temperature": temperature,
        "max_tokens": max_tokens,
        "json_mode": json_mode,
        "reasoning_effort": _effective_effort(model, reasoning_effort),
        "prompt_version": prompt_version,
    }

    try:
        _start_spans(record)
        api_key = _get_api_key()
        payload = _build_payload(
            messages, model, temperature, max_tokens, json_mode, reasoning_effort=reasoning_effort
        )
        headers = _build_headers(api_key)

        async with _open_client(client, timeout_s) as http:
            data = await _post_with_retries(http, payload, headers, timeout_s, max_retries, record)

        text, usage, finish_reason = _parse_completion(data)

        record.output = text
        record.finish_reason = finish_reason
        record.prompt_tokens = _as_int(usage.get("prompt_tokens"))
        record.completion_tokens = _as_int(usage.get("completion_tokens"))
        record.total_tokens = _as_int(usage.get("total_tokens"))

        if not text.strip():
            hint = " (hit max_tokens before answering)" if finish_reason == "length" else ""
            raise LLMResponseError(f"Groq returned an empty completion, finish_reason={finish_reason}{hint}")

        return LLMResult(
            text=text,
            model=model,
            prompt_tokens=record.prompt_tokens,
            completion_tokens=record.completion_tokens,
            total_tokens=record.total_tokens,
            latency_s=time.perf_counter() - started,
            attempts=record.attempts,
            finish_reason=finish_reason,
        )

    except LLMError as exc:
        record.status = exc.status
        record.error = str(exc)
        raise
    except Exception as exc:                                # a bug, not a provider failure
        record.status = "error"
        record.error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _finish(record, started)


async def chat_stream(
    messages: list[dict],
    *,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.7,
    max_tokens: int = 1000,
    timeout_s: float = 120.0,
    node: str = "unknown",
    client: Optional[httpx.AsyncClient] = None,
) -> AsyncIterator[str]:
    """
    Stream a chat completion, yielding text chunks as they arrive (Server-Sent Events).

    Streams are not retried: once chunks have been yielded they cannot be taken back.
    The observer record is sent when the stream ends (or is closed early).
    """
    if not messages:
        raise ValueError("messages must not be empty")

    started = time.perf_counter()
    record = LLMCallRecord(node=node, model=model, messages=messages, streamed=True, attempts=1)
    record.params = {"temperature": temperature, "max_tokens": max_tokens, "stream": True}
    parts: list[str] = []

    try:
        _start_spans(record)
        api_key = _get_api_key()
        payload = _build_payload(messages, model, temperature, max_tokens, stream=True)
        headers = _build_headers(api_key)

        async with _open_client(client, timeout_s) as http:
            try:
                async with http.stream(
                    "POST", CHAT_COMPLETIONS_URL, headers=headers, json=payload, timeout=timeout_s
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()              # so the error body can be shown
                        record.http_status = response.status_code
                    response.raise_for_status()

                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            delta = json.loads(chunk)["choices"][0].get("delta", {})
                        except (json.JSONDecodeError, KeyError, IndexError, TypeError, AttributeError):
                            continue                        # skip keep-alives and malformed lines
                        content = delta.get("content")
                        if content:
                            parts.append(content)
                            yield content
            except (httpx.HTTPError, httpx.StreamError) as exc:
                raise _translate(exc, timeout_s) from exc

    except LLMError as exc:
        record.status = exc.status
        record.error = str(exc)
        raise
    except Exception as exc:
        record.status = "error"
        record.error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        record.output = "".join(parts)
        _finish(record, started)

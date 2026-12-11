"""Langfuse tracing (optional, safe by default).

What gets traced
  request trace   one root span per request on /plans, /insights, /executions, /rag
   +- node spans  one child span per LangGraph node: name, duration, degraded flag. The graph
   |              state is NEVER sent: it holds the user's financial data.
   +- generations one per LLM call: model, redacted messages and answer, token usage,
                  status, attempts, finish reason.
  Metrics (Prometheus) say THAT something is slow or failing. A trace says WHY, for one request.

Safe by default
  * No LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY -> everything here is a no-op. The app
    runs exactly as before, and the `langfuse` package is not even imported.
  * Tracing can never break a request: every SDK call is wrapped, failures are logged at
    debug/warning level and swallowed.
  * Text is redacted by `redact()` BEFORE it is handed to the SDK (emails, phone numbers,
    card/account/ID numbers, API keys, tokens). Set LANGFUSE_CAPTURE_CONTENT=false to send no
    prompt or answer text at all (only sizes, timings and statuses).
  * Users appear only as a keyed hash (`user_hash`), never an id or email.
  * Prometheus labels never contain request ids; Langfuse metadata does (to join logs to traces).

Configuration (backend/.env, or Space secrets in production)
  LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY   from your Langfuse project settings
  LANGFUSE_BASE_URL                          https://cloud.langfuse.com (EU, default) or
                                             https://us.cloud.langfuse.com
  LANGFUSE_TRACING_ENABLED=false             optional: switch tracing off while keeping the keys
  LANGFUSE_CAPTURE_CONTENT=false             optional: do not send prompt/answer text

Check your keys:   python -m app.observability.tracing
"""
from __future__ import annotations

import functools
import hashlib
import hmac
import inspect
import logging
import os
import re
import sys
from typing import Any, Callable, Optional

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.observability.request_id import get_request_id

logger = logging.getLogger("vaultai.tracing")

# Only these routes do LLM / graph work. Tracing everything would burn free-tier quota on
# health checks, logins and expense CRUD.
TRACED_PREFIXES: tuple[str, ...] = ("/plans", "/insights", "/executions", "/rag", "/bills", "/expenses/parse")

# The Bills page polls GET /bills/{id} every few seconds while a bill is being read. Tracing each
# poll would bury the useful traces (the upload and the confirm) and burn the free quota.
UNTRACED_GET_PREFIXES: tuple[str, ...] = ("/bills",)

_MAX_TEXT_CHARS = 4000        # per message / answer; keeps trace payloads small


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")
_API_KEY = re.compile(r"\b(?:gsk|sk|pk|lsv2|xox[bp]|ghp|hf)[-_][A-Za-z0-9_-]{16,}")
_AWS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_PAN = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")                    # Indian PAN
_IFSC = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
# "Not part of a longer number": no digit before; no digit after, and no ",5" / ".5" after
# either (that would be a thousands separator or a decimal). A sentence-ending "." is fine.
_AADHAAR_SPACED = re.compile(r"(?<!\d)(?<!\d[ -])\d{4}[ -]\d{4}[ -]\d{4}(?![ -]?\d)")
_PHONE_INTL = re.compile(r"\+\d{1,3}[ -]?\d{4,5}[ -]?\d{4,6}(?!\d)")
_CARD_CANDIDATE = re.compile(r"(?<![\d.,])\d(?:[ -]?\d){12,18}(?!\d|[.,]\d)")
_LONG_DIGITS = re.compile(r"(?<![\d.,])\d{9,18}(?!\d|[.,]\d)")      # accounts, 10-digit mobiles


def _luhn_ok(digits: str) -> bool:
    """Card-number checksum. Lets us redact real card numbers without mangling lists of amounts."""
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        flip = not flip
    return total % 10 == 0


def _redact_cards(match: re.Match) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return "[CARD]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else match.group(0)


def redact(text: Any) -> str:
    """Return `text` with personal data and secrets replaced by [LABELS]. Never raises."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    out = _JWT.sub("[TOKEN]", text)
    out = _BEARER.sub("Bearer [TOKEN]", out)
    out = _API_KEY.sub("[API_KEY]", out)
    out = _AWS_KEY.sub("[API_KEY]", out)
    out = _EMAIL.sub("[EMAIL]", out)
    out = _CARD_CANDIDATE.sub(_redact_cards, out)
    out = _AADHAAR_SPACED.sub("[ID_NUMBER]", out)
    out = _PHONE_INTL.sub("[PHONE]", out)
    out = _PAN.sub("[PAN]", out)
    out = _IFSC.sub("[IFSC]", out)
    out = _LONG_DIGITS.sub("[NUMBER]", out)
    if len(out) > _MAX_TEXT_CHARS:
        out = out[:_MAX_TEXT_CHARS] + f"... [truncated, {len(text)} chars total]"
    return out


def _redact_content(content: Any) -> str:
    """Message content is a string, or a list of parts when the call includes images.

    Pictures are never sent to Langfuse (they are a whole bill: a few hundred KB of base64 and
    personal data). Only a placeholder is kept, and text parts are redacted as usual.
    """
    if not isinstance(content, list):
        return redact(content)
    parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text":
            parts.append(redact(part.get("text", "")))
        elif isinstance(part, dict) and part.get("type") == "image_url":
            parts.append("[image not recorded]")
        else:
            parts.append("[unsupported content part]")
    return "\n".join(parts)


def redact_messages(messages: list[dict]) -> list[dict]:
    return [{"role": str(m.get("role", "")), "content": _redact_content(m.get("content", ""))} for m in messages]


def user_hash(user_id: Any) -> Optional[str]:
    """A stable, non-reversible tag for a user, keyed with SECRET_KEY. None if unknown."""
    if user_id is None:
        return None
    key = os.getenv("SECRET_KEY", "vaultai").encode()
    return hmac.new(key, str(user_id).encode(), hashlib.sha256).hexdigest()[:16]


def capture_content() -> bool:
    return os.getenv("LANGFUSE_CAPTURE_CONTENT", "true").strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

_client: Any = None
_resolved = False
_injected: Any = None          # tests only


def _tracing_wanted() -> bool:
    if os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower() in ("0", "false", "no", "off"):
        return False
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY", "").strip() and os.getenv("LANGFUSE_SECRET_KEY", "").strip())


def get_client() -> Any:
    """The Langfuse client, or None when tracing is off / not configured / the SDK is missing."""
    global _client, _resolved
    if _injected is not None:
        return _injected
    if _resolved:
        return _client
    _resolved = True
    if not _tracing_wanted():
        logger.info("Langfuse tracing is off (keys not set or LANGFUSE_TRACING_ENABLED=false)")
        return None
    try:
        from langfuse import Langfuse          # imported lazily: only needed when tracing is on

        os.environ.setdefault("LANGFUSE_TRACING_ENVIRONMENT", os.getenv("ENV", "dev"))
        _client = Langfuse()                   # reads the LANGFUSE_* variables
        logger.info("Langfuse tracing is on")
    except Exception as exc:                   # package missing, bad config, ...
        logger.warning("Langfuse tracing disabled: %s: %s", type(exc).__name__, exc)
        _client = None
    return _client


def shutdown_tracing() -> None:
    """Flush buffered data and stop the SDK's background threads. Blocking: call from a thread."""
    global _client, _resolved
    client, _client, _resolved = _client, None, False
    if client is not None:
        try:
            client.shutdown()
        except Exception:
            logger.debug("Langfuse shutdown failed", exc_info=True)


def use_client(client: Any) -> None:
    """Force `client` (a fake in tests). Pass None to undo."""
    global _injected
    _injected = client


def reset() -> None:
    global _client, _resolved, _injected
    _client, _resolved, _injected = None, False, None


def current_trace_id() -> Optional[str]:
    """The Langfuse trace id of the request being handled, or None when tracing is off. Stored on plans and
    insight executions, so feedback given later can be attached to the trace that produced the answer."""
    client = get_client()
    if client is None:
        return None
    try:
        return client.get_current_trace_id() or None
    except Exception:
        logger.debug("could not read the current trace id", exc_info=True)
        return None


def score_feedback(trace_id: str, score_id: str, positive: bool, comment: Optional[str]) -> bool:
    """Send a user's thumbs up/down to Langfuse as the BOOLEAN score "user_feedback" on `trace_id`.

    score_id is stable per (user, answer), so changing a vote overwrites the score instead of adding one.
    The comment is redacted, and left out entirely when LANGFUSE_CAPTURE_CONTENT=false. Never raises.
    """
    client = get_client()
    if client is None or not trace_id:
        return False
    try:
        client.create_score(
            name="user_feedback",
            value=1 if positive else 0,
            data_type="BOOLEAN",
            trace_id=trace_id,
            score_id=score_id,
            comment=redact(comment)[:_MAX_TEXT_CHARS] if comment and capture_content() else None,
        )
        return True
    except Exception:
        logger.warning("could not send feedback score to Langfuse", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# SafeSpan: a context manager that can never raise because of the SDK
# ---------------------------------------------------------------------------

class SafeSpan:
    """`with SafeSpan(client, "name", metadata={...}) as span: ...; span.update(...)`.

    Starts a span that becomes the parent of spans created inside the block (OpenTelemetry
    context, which follows asyncio tasks). If anything in the SDK fails, the block still runs.
    """

    def __init__(self, client: Any, name: str, **kwargs: Any) -> None:
        self._client, self._name, self._kwargs = client, name, kwargs
        self._cm: Any = None
        self._span: Any = None

    def __enter__(self) -> "SafeSpan":
        try:
            self._cm = self._client.start_as_current_observation(as_type="span", name=self._name, **self._kwargs)
            self._span = self._cm.__enter__()
        except Exception:
            logger.debug("could not start span %s", self._name, exc_info=True)
            self._cm = self._span = None
        return self

    def update(self, **kwargs: Any) -> None:
        if self._span is None:
            return
        try:
            self._span.update(**kwargs)
        except Exception:
            logger.debug("could not update span %s", self._name, exc_info=True)

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._cm is not None:
            try:
                self._cm.__exit__(exc_type, exc, tb)
            except Exception:
                logger.debug("could not end span %s", self._name, exc_info=True)
        return False                            # never swallow the caller's exception


# ---------------------------------------------------------------------------
# MCP tool calls (V9)
# ---------------------------------------------------------------------------

class McpTrace:
    """One trace per MCP tool call: `with McpTrace(tool, ...) as t: ...; t.finish(status=...)`.

    Named "mcp <tool>", tagged "mcp" and "mcp-read" / "mcp-write", metadata source=mcp. Like the request
    traces it carries the user only as user_hash, and it never carries the arguments (only their hash) or
    the answer (only its size): both can hold the user's own text and financial data. Does nothing when
    tracing is off, and never raises.
    """

    def __init__(self, tool: str, *, scope: str, user_id: Any, args_hash: str) -> None:
        self._tool, self._scope = tool, scope
        self._metadata = {"source": "mcp", "tool": tool, "scope": scope, "user_hash": user_hash(user_id) or ""}
        self._args_hash = args_hash
        self._attrs: Any = None
        self._span: Optional[SafeSpan] = None

    def __enter__(self) -> "McpTrace":
        client = get_client()
        if client is None:
            return self
        try:
            from langfuse import propagate_attributes
            self._attrs = propagate_attributes(
                trace_name=f"mcp {self._tool}", tags=["mcp", f"mcp-{self._scope}"], metadata=self._metadata,
            )
            self._attrs.__enter__()
        except Exception:
            logger.debug("could not set MCP trace attributes", exc_info=True)
            self._attrs = None
        self._span = SafeSpan(client, f"mcp {self._tool}", input={"tool": self._tool, "args_hash": self._args_hash},
                              metadata={**self._metadata, "request_id": get_request_id()}).__enter__()
        return self

    def finish(self, *, status: str, error: Optional[str], output_chars: int, duration_ms: int) -> None:
        if self._span is None:
            return
        update: dict[str, Any] = {"output": {"status": status, "output_chars": output_chars, "duration_ms": duration_ms}}
        if error:
            update["status_message"] = redact(error)[:200]
        if status == "error":
            update["level"] = "ERROR"
        elif status != "ok":
            update["level"] = "WARNING"
        self._span.update(**update)

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._span is not None:
            self._span.__exit__(exc_type, exc, tb)
        if self._attrs is not None:
            try:
                self._attrs.__exit__(exc_type, exc, tb)
            except Exception:
                logger.debug("could not close MCP trace attributes", exc_info=True)
        return False


# ---------------------------------------------------------------------------
# LLM generations (gateway span hook)
# ---------------------------------------------------------------------------

def start_llm_generation(record) -> Optional[Callable]:
    """Gateway span hook: open a Langfuse generation before the call, return the function that closes it."""
    client = get_client()
    if client is None:
        return None

    with_content = capture_content()
    generation = client.start_observation(          # manual form: does not change the active parent
        as_type="generation",
        name=record.node,
        model=record.model,
        input=redact_messages(record.messages) if with_content else None,
        metadata={
            "request_id": get_request_id(),
            "streamed": record.streamed,
            **{k: v for k, v in record.params.items() if v is not None},
        },
    )

    def end(finished) -> None:
        try:
            usage = {
                key: value
                for key, value in (
                    ("input", finished.prompt_tokens),
                    ("output", finished.completion_tokens),
                    ("total", finished.total_tokens),
                )
                if value is not None
            }
            update: dict[str, Any] = {
                "output": redact(finished.output) if with_content else None,
                "metadata": {
                    "status": finished.status,
                    "attempts": finished.attempts,
                    "finish_reason": finished.finish_reason,
                    "http_status": finished.http_status,
                    "latency_s": round(finished.latency_s, 3),
                    "output_chars": len(finished.output or ""),
                },
            }
            if usage:
                update["usage_details"] = usage
            if finished.status != "ok":
                update["level"] = "ERROR"
                update["status_message"] = redact(finished.error or finished.status)
            generation.update(**update)
        finally:
            generation.end()

    return end


# ---------------------------------------------------------------------------
# Graph nodes
# ---------------------------------------------------------------------------

def _node_summary(result: Any) -> dict:
    """What we record about a node's output: only whether it degraded, never the state."""
    if isinstance(result, dict) and "degraded" in result:
        return {"degraded": bool(result["degraded"])}
    return {}


def traced_node(name: str, fn: Callable) -> Callable:
    """Wrap a LangGraph node function so each run becomes a child span. Keeps sync/async kind."""
    span_name = f"node:{name}"

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def async_wrapper(*args, **kwargs):
            client = get_client()
            if client is None:
                return await fn(*args, **kwargs)
            with SafeSpan(client, span_name, metadata={"node": name}) as span:
                result = await fn(*args, **kwargs)
                span.update(metadata={"node": name, **_node_summary(result)})
                return result
        return async_wrapper

    @functools.wraps(fn)
    def sync_wrapper(*args, **kwargs):
        client = get_client()
        if client is None:
            return fn(*args, **kwargs)
        with SafeSpan(client, span_name, metadata={"node": name}) as span:
            result = fn(*args, **kwargs)
            span.update(metadata={"node": name, **_node_summary(result)})
            return result
    return sync_wrapper


# ---------------------------------------------------------------------------
# Request root span (ASGI middleware)
# ---------------------------------------------------------------------------

_ID_SEGMENT = re.compile(r"/(?:\d+|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27})(?=/|$)")


def _collapse_ids(path: str) -> str:
    """'/plans/17/steps' -> '/plans/{id}/steps', so trace names group nicely."""
    return _ID_SEGMENT.sub("/{id}", path)


class TracingMiddleware:
    """Opens the root span of each traced request. Add it BELOW RequestIdMiddleware."""

    def __init__(self, app: ASGIApp, prefixes: tuple[str, ...] = TRACED_PREFIXES) -> None:
        self.app = app
        self.prefixes = prefixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") == "OPTIONS" or not scope["path"].startswith(self.prefixes):
            await self.app(scope, receive, send)
            return
        if scope.get("method") == "GET" and scope["path"].startswith(UNTRACED_GET_PREFIXES):
            await self.app(scope, receive, send)               # polled endpoints: see UNTRACED_GET_PREFIXES
            return
        client = get_client()
        if client is None:
            await self.app(scope, receive, send)
            return

        method, path = scope["method"], _collapse_ids(scope["path"])
        status = {"code": 500}                      # if the app raises, the client sees a 500

        async def send_and_note_status(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        with SafeSpan(client, f"{method} {path}", input={"method": method, "path": path}) as span:
            try:
                await self.app(scope, receive, send_and_note_status)
            finally:
                route = getattr(scope.get("route"), "path", None)
                state = scope.get("state") or {}
                update: dict[str, Any] = {
                    "output": {"status": status["code"]},
                    "metadata": {
                        "request_id": get_request_id(),
                        "route": route,
                        "user_hash": user_hash(state.get("user_id")),
                    },
                }
                if status["code"] >= 500:
                    update["level"] = "ERROR"
                span.update(**update)


# ---------------------------------------------------------------------------
# Credential check:  python -m app.observability.tracing
# ---------------------------------------------------------------------------

def _check() -> int:
    from dotenv import load_dotenv

    load_dotenv()                               # reads backend/.env when run from backend/
    public = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    print("LANGFUSE_PUBLIC_KEY set :", bool(public.strip()), f"(starts with {public[:7]!r})" if public else "")
    print("LANGFUSE_SECRET_KEY set :", bool(os.getenv("LANGFUSE_SECRET_KEY", "").strip()))
    print("LANGFUSE_BASE_URL       :", os.getenv("LANGFUSE_BASE_URL", "(not set, SDK default = EU cloud)"))
    if not _tracing_wanted():
        print("RESULT: not configured. Set both keys in backend/.env (and not LANGFUSE_TRACING_ENABLED=false).")
        return 1
    try:
        from langfuse import Langfuse
    except ImportError:
        print("RESULT: the langfuse package is not installed. Run: pip install -r requirements.txt")
        return 1
    try:
        client = Langfuse()
        ok = client.auth_check()                # docs disagree on raise-vs-False, so handle both
    except Exception as exc:
        print(f"RESULT: credentials or host rejected: {type(exc).__name__}: {exc}")
        return 1
    print("RESULT:", "credentials OK" if ok else "credentials or host rejected")
    try:
        client.shutdown()
    except Exception:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_check())

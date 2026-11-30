"""Request IDs: one short id per HTTP request, visible everywhere that request leaves a trace.

What you get
  * Every response carries an `X-Request-ID` header.
  * Every log line written while the request is handled (route code, the LLM gateway,
    agent nodes, background tasks) shows that id:
        2026-11-29 10:15:02,118 | INFO | 3f9c0e5a7b1d4c28a6e1f0b2c4d5e6f7 | llm call node=budget_explain ...
  * A user can quote the id from a failed request and you can `grep` the log for it.

How
  * `RequestIdMiddleware` (pure ASGI) picks the id and stores it in a ContextVar. A ContextVar
    is "a variable that is separate for each running request", even when many requests
    are handled at the same time. asyncio tasks and threadpool calls inherit it.
  * `install_request_id_logging()` makes every log record carry `record.request_id`, read
    from that ContextVar ("-" outside a request), so the log format can print it.

Safety
  * A client may send its own `X-Request-ID` (handy when a gateway or frontend already made
    one). It is only accepted if it is 8-64 characters of [A-Za-z0-9._-]. Anything else is
    replaced, so a client cannot inject newlines or fake log lines.
  * The id is for logs and headers only. It is NEVER a Prometheus label: every request has a
    different one, which would create unlimited time series.
"""
from __future__ import annotations

import logging
import re
import uuid
from contextvars import ContextVar

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HEADER_NAME = "X-Request-ID"
NO_REQUEST = "-"                      # what logs show outside a request (startup, shutdown)

_VALID_INCOMING = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

request_id_var: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)


def new_request_id() -> str:
    return uuid.uuid4().hex           # 32 hex characters


def choose_request_id(incoming: str | None) -> str:
    """The client's id if it is well-formed, otherwise a fresh one."""
    if incoming and _VALID_INCOMING.fullmatch(incoming):
        return incoming
    return new_request_id()


def get_request_id() -> str:
    """The current request's id ('-' when not inside a request)."""
    return request_id_var.get()


class RequestIdMiddleware:
    """Assigns the id, exposes it to logs, and adds it to the response headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":                       # lifespan / websocket: nothing to do
            await self.app(scope, receive, send)
            return

        request_id = choose_request_id(Headers(scope=scope).get(HEADER_NAME))
        # Also kept on the request so handlers that run *outside* this middleware
        # (the 500 handler) can still read it: request.state.request_id
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_var.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                MutableHeaders(scope=message)[HEADER_NAME] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            request_id_var.reset(token)


_installed = False


def install_request_id_logging() -> None:
    """Give every log record a `request_id` attribute. Safe to call more than once."""
    global _installed
    if _installed:
        return
    previous_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = previous_factory(*args, **kwargs)
        record.request_id = request_id_var.get()
        return record

    logging.setLogRecordFactory(factory)
    _installed = True


LOG_FORMAT = "%(asctime)s | %(levelname)s | %(request_id)s | %(message)s"

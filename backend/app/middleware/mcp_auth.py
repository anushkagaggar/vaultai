"""Bearer-token check in front of the MCP HTTP endpoint (V9).

A plain ASGI wrapper around the MCP app. For every HTTP request it reads `Authorization: Bearer vat_...`,
checks the token in the database (app.services.api_tokens.verify: hash lookup, not revoked, not expired,
user active) and either
  * answers 401 with `WWW-Authenticate: Bearer` and never calls the MCP app, or
  * leaves the Principal on the request state (key gateway.STATE_KEY) for the tools to read.

The check runs on every request, so a revoked token is refused at its next call. Only VaultAI tokens are
accepted here; the browser's login JWT is not.
"""
from __future__ import annotations

import json

from starlette.types import ASGIApp, Receive, Scope, Send

from app.mcp import deps
from app.mcp.gateway import STATE_KEY
from app.services import api_tokens


def _bearer(scope: Scope) -> str | None:
    for name, value in scope.get("headers") or ():
        if name == b"authorization":
            text = value.decode("latin-1")
            kind, _, token = text.partition(" ")
            return token.strip() if kind.lower() == "bearer" else None
    return None


async def _unauthorized(send: Send) -> None:
    body = json.dumps({"detail": "A valid VaultAI token is required (Authorization: Bearer vat_...)."}).encode()
    await send({
        "type": "http.response.start",
        "status": 401,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b'Bearer realm="vaultai-mcp"'),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class McpAuthMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        async with deps.session() as db:
            principal = await api_tokens.verify(db, _bearer(scope))
        if principal is None:
            await _unauthorized(send)
            return
        state = scope.setdefault("state", {})
        state[STATE_KEY] = principal
        state["user_id"] = principal.user_id        # for the request log line (middleware/logging.py)
        await self.app(scope, receive, send)

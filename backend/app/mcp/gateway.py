"""The one path every MCP tool call takes: `call`.

    1. who is calling   HTTP: the principal McpAuthMiddleware put on the request (token checked per request);
                        stdio: the token in the VAULTAI_TOKEN environment variable, checked again on every
                        call, so revoking it in the UI stops a running Claude Desktop at its next call.
    2. scope            every tool needs "read"; write tools (later) need "write".
    3. rate limit       MCP_RATE_LIMIT calls per minute per token (Redis when available, else memory).
    4. run              app.tools.run_tool with the principal's user id: read-only transaction,
                        arguments checked in code, no user argument exists.
    5. output           control characters stripped, size capped (safety.render).
    6. record           one mcp_audit row and one vaultai_mcp_calls_total{tool,status} increment, always.

A refused or failed call raises the SDK's ToolError: the client sees an error result with a short,
safe message, never a stack trace.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

from mcp.server.fastmcp import Context
from mcp.server.fastmcp.exceptions import ToolError as McpToolError

from app.mcp import deps, safety
from app.middleware import ratelimit
from app.models.api_token import McpAudit
from app.observability.metrics import MCP_CALLS
from app.services import api_tokens
from app.services.api_tokens import Principal
from app.tools import ToolError, run_tool

logger = logging.getLogger("vaultai.mcp")

STDIO_TOKEN_ENV = "VAULTAI_TOKEN"
STATE_KEY = "mcp_principal"         # where McpAuthMiddleware leaves the principal on the request
MCP_RATE_LIMIT = 60                 # calls per ratelimit.WINDOW (60 s) per token


class Refused(Exception):
    """A call stopped before or while running; status is the audit status."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


async def principal_for(ctx: Optional[Context]) -> Principal:
    request = ctx.request_context.request if ctx is not None else None
    if request is not None:                                   # streamable HTTP
        principal = getattr(request.state, STATE_KEY, None)
    else:                                                     # stdio (or the in-memory test client)
        async with deps.session() as db:
            principal = await api_tokens.verify(db, os.getenv(STDIO_TOKEN_ENV))
    if principal is None:
        raise McpToolError(
            "Not authenticated: the VaultAI token is missing, revoked or expired. Create a new one in Settings > Tokens."
        )
    return principal


async def _audit(principal: Principal, tool: str, args: dict, status: str, error: Optional[str], ms: int) -> None:
    MCP_CALLS.labels(tool, status).inc()
    try:
        async with deps.session() as db:
            db.add(McpAudit(
                token_id=principal.token_id, user_id=principal.user_id, tool=tool,
                args_hash=safety.args_hash(args), status=status,
                error=(error or None) and error[:200], duration_ms=ms,
            ))
            await db.commit()
    except Exception:                       # the audit must never turn a good answer into an error
        logger.exception("mcp audit write failed for tool %s", tool)


async def call(ctx: Optional[Context], tool: str, args: dict[str, Any], *, scope: str = "read") -> str:
    principal = await principal_for(ctx)
    started = time.perf_counter()
    status, error = "ok", None
    try:
        if not principal.can(scope):
            raise Refused("denied", f"This token does not have the '{scope}' scope.")
        count, retry_after = await ratelimit.count_hit(f"mcp:{principal.token_id}")
        if count > MCP_RATE_LIMIT:
            raise Refused("rate_limited", f"Too many calls. Try again in {retry_after} seconds.")
        try:
            result = await run_tool(tool, args, user_id=principal.user_id, engine=deps.engine(), today=deps.today())
            return safety.render(result["result"])
        except (ToolError, safety.OutputTooLarge) as exc:
            raise Refused("error", str(exc)) from None
    except Refused as exc:
        status, error = exc.status, str(exc)
        raise McpToolError(error) from None
    except Exception:
        status, error = "error", "internal error"
        logger.exception("mcp tool %s failed", tool)
        raise McpToolError("Something went wrong on the VaultAI side. Try again later.") from None
    finally:
        await _audit(principal, tool, args, status, error, int((time.perf_counter() - started) * 1000))

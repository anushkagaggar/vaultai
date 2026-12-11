"""The one path every MCP tool call takes: `call`.

    1. who is calling   HTTP: the principal McpAuthMiddleware put on the request (token checked per request);
                        stdio: the token in the VAULTAI_TOKEN environment variable, checked again on every
                        call, so revoking it in the UI stops a running Claude Desktop at its next call.
    2. scope            read tools need "read"; write tools need "write" AND MCP_ENABLE_WRITES=true on the
                        server (checked again on every call, so turning it off takes effect at once).
    3. rate limit       MCP_RATE_LIMIT calls per minute per token, and MCP_WRITE_RATE_LIMIT writes
                        (Redis when available, else memory).
    4. run              reads: app.tools.run_tool with the principal's user id (read-only transaction,
                        arguments checked in code); writes: the tool's own function, given the principal,
                        which goes through app.services.expense_service. No tool has a user argument.
    5. output           control characters stripped, size capped (safety.render).
    6. record           one mcp_audit row and one vaultai_mcp_calls_total{tool,status} increment, always;
                        and, when Langfuse keys are set, one trace "mcp <tool>" tagged "mcp" (metadata
                        source=mcp, the user hash and the arguments' hash; never the arguments or the answer).

A refused or failed call raises the SDK's ToolError: the client sees an error result with a short,
safe message, never a stack trace.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Awaitable, Callable, Optional

from mcp.server.fastmcp import Context
from mcp.server.fastmcp.exceptions import ToolError as McpToolError

from app.mcp import deps, safety
from app.middleware import ratelimit
from app.models.api_token import McpAudit
from app.observability import tracing
from app.observability.metrics import MCP_CALLS
from app.services import api_tokens
from app.services.api_tokens import Principal
from app.tools import ToolError, run_tool

logger = logging.getLogger("vaultai.mcp")

STDIO_TOKEN_ENV = "VAULTAI_TOKEN"
STATE_KEY = "mcp_principal"         # where McpAuthMiddleware leaves the principal on the request
MCP_RATE_LIMIT = 60                 # calls per ratelimit.WINDOW (60 s) per token
MCP_WRITE_RATE_LIMIT = 10           # of which writes

WRITES_ENV = "MCP_ENABLE_WRITES"    # off unless set to true: write tools are neither listed nor run
DELETE_ENV = "MCP_ENABLE_DELETE"    # delete_expense additionally needs this


def _flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


def writes_enabled() -> bool:
    return _flag(WRITES_ENV)


def deletes_enabled() -> bool:
    return writes_enabled() and _flag(DELETE_ENV)


class BadRequest(Exception):
    """A write the tool refuses (bad value, unknown expense). The message is shown to the client."""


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


async def _audit(principal: Principal, tool: str, args_hash: str, status: str, error: Optional[str], ms: int) -> None:
    MCP_CALLS.labels(tool, status).inc()
    try:
        async with deps.session() as db:
            db.add(McpAudit(
                token_id=principal.token_id, user_id=principal.user_id, tool=tool,
                args_hash=args_hash, status=status,
                error=(error or None) and error[:200], duration_ms=ms,
            ))
            await db.commit()
    except Exception:                       # the audit must never turn a good answer into an error
        logger.exception("mcp audit write failed for tool %s", tool)


Runner = Callable[[Principal], Awaitable[Any]]


async def _execute(principal: Principal, tool: str, args: dict[str, Any], scope: str, run: Optional[Runner]) -> str:
    """Checks, then the tool itself. Raises Refused for anything the client should see as an error."""
    if not principal.can(scope):
        raise Refused("denied", f"This token does not have the '{scope}' scope.")
    if scope == "write" and not writes_enabled():
        raise Refused("denied", "Changes through MCP are turned off on this VaultAI server.")
    count, retry_after = await ratelimit.count_hit(f"mcp:{principal.token_id}")
    if count > MCP_RATE_LIMIT:
        raise Refused("rate_limited", f"Too many calls. Try again in {retry_after} seconds.")
    if scope == "write":
        count, retry_after = await ratelimit.count_hit(f"mcp-write:{principal.token_id}")
        if count > MCP_WRITE_RATE_LIMIT:
            raise Refused("rate_limited", f"Too many changes. Try again in {retry_after} seconds.")
    try:
        if run is None:
            result = (await run_tool(tool, args, user_id=principal.user_id, engine=deps.engine(),
                                     today=deps.today()))["result"]
        else:
            result = await run(principal)
        return safety.render(result)
    except (ToolError, BadRequest, safety.OutputTooLarge) as exc:
        raise Refused("error", str(exc)) from None


async def call(ctx: Optional[Context], tool: str, args: dict[str, Any], *, scope: str = "read",
               run: Optional[Runner] = None) -> str:
    """Run one tool call. `run` is given for write tools; read tools run through app.tools.run_tool."""
    principal = await principal_for(ctx)
    started = time.perf_counter()
    status, error, text = "ok", None, ""
    args_hash = safety.args_hash(args)
    with tracing.McpTrace(tool, scope=scope, user_id=principal.user_id, args_hash=args_hash) as trace:
        try:
            text = await _execute(principal, tool, args, scope, run)
            return text
        except Refused as exc:
            status, error = exc.status, str(exc)
            raise McpToolError(error) from None
        except Exception:
            status, error = "error", "internal error"
            logger.exception("mcp tool %s failed", tool)
            raise McpToolError("Something went wrong on the VaultAI side. Try again later.") from None
        finally:
            ms = int((time.perf_counter() - started) * 1000)
            trace.finish(status=status, error=error, output_chars=len(text), duration_ms=ms)
            await _audit(principal, tool, args_hash, status, error, ms)

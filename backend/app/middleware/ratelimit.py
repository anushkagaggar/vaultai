"""Per-IP, per-route rate limiting (fixed window).

Used as a FastAPI dependency:   `_: None = Depends(rate_limit)`

How it works
  Each (route, IP) pair has a counter that lives for WINDOW seconds. Every request adds 1;
  once the counter passes RATE_LIMIT the request gets 429 until the counter expires.

Where the counter lives
  * Redis when available - shared by all API instances, survives restarts.
  * In process memory otherwise (Redis unset, or down). Correct for one instance only;
    that is the same behaviour the app had before Redis.
"""
from __future__ import annotations

import logging
import math
import time

from fastapi import HTTPException, Request

from app.core import redis as redis_core
from app.observability.metrics import RATELIMIT_BLOCKED

logger = logging.getLogger("vaultai.ratelimit")

RATE_LIMIT = 5        # requests allowed per window
WINDOW = 60           # seconds

_KEY_PREFIX = "vaultai:rl"
_MAX_MEMORY_KEYS = 10_000

# key -> (count, window_ends_at on the monotonic clock)
_memory: dict[str, tuple[int, float]] = {}


def reset() -> None:
    """Forget all in-memory counters (tests)."""
    _memory.clear()


def _limiter_name(request: Request) -> str:
    """Route template such as '/auth/login'; fixed set of values, safe as a key and metric label."""
    route = request.scope.get("route")
    return getattr(route, "path", None) or "unknown"


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _hit_memory(key: str) -> tuple[int, int]:
    """Count one request in memory. Returns (count in this window, seconds until it resets)."""
    now = time.monotonic()
    count, ends_at = _memory.get(key, (0, 0.0))
    if now >= ends_at:                              # no window yet, or the old one expired
        count, ends_at = 0, now + WINDOW
    count += 1
    _memory[key] = (count, ends_at)

    if len(_memory) > _MAX_MEMORY_KEYS:             # keep memory bounded: drop expired windows
        for k in [k for k, (_, end) in _memory.items() if end <= now]:
            del _memory[k]
    return count, max(1, math.ceil(ends_at - now))


async def _hit_redis(client, key: str) -> tuple[int, int]:
    """Count one request in Redis. Returns (count in this window, seconds until it resets)."""
    pipe = client.pipeline(transaction=True)        # both commands run together, atomically
    pipe.incr(key)
    pipe.ttl(key)
    count, ttl = await pipe.execute()
    if ttl < 0:                                     # -1: no expiry yet (first hit of the window)
        await client.expire(key, WINDOW)
        ttl = WINDOW
    return int(count), int(ttl)


async def _hit(key: str) -> tuple[int, int]:
    client = redis_core.get_redis()
    if client is not None:
        try:
            result = await _hit_redis(client, key)
            redis_core.mark_up()
            return result
        except redis_core.REDIS_ERRORS_TUPLE as exc:
            redis_core.mark_down("ratelimit", exc)
    return _hit_memory(key)


async def _check(request: Request, limit: int) -> None:
    name = _limiter_name(request)
    key = f"{_KEY_PREFIX}:{name}:{_client_ip(request)}"

    count, retry_after = await _hit(key)

    if count > limit:
        RATELIMIT_BLOCKED.labels(name).inc()
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try later.",
            headers={"Retry-After": str(retry_after)},
        )


async def rate_limit(request: Request) -> None:
    """Default limit (RATE_LIMIT per WINDOW) for the sensitive routes: login, register, bill upload."""
    await _check(request, RATE_LIMIT)


async def count_hit(key: str) -> tuple[int, int]:
    """Count one hit on a key of the caller's choosing, in the same store and WINDOW as the route limits.

    Used by the MCP gateway to limit per token (key "mcp:<token id>") rather than per IP and route.
    Returns (count in this window, seconds until it resets); the caller decides what is too many.
    """
    return await _hit(f"{_KEY_PREFIX}:{key}")


def rate_limited(max_requests: int):
    """A dependency with its own limit per WINDOW, for routes that are used more often (voice, parsing)."""
    async def dependency(request: Request) -> None:
        await _check(request, max_requests)
    return dependency

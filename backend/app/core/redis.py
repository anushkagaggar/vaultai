"""Optional shared Redis connection.

Redis is an *accelerator*, never a requirement:
  * REDIS_URL unset          -> get_redis() returns None, callers use in-memory fallbacks.
  * Redis configured but down -> the first failure calls mark_down(); for COOLDOWN_S seconds
    get_redis() returns None (so requests are not each delayed by a connect timeout), then
    we try again.

The app must keep working in all three situations (that is also how the HF Space runs
until you give it an Upstash URL).

REDIS_URL examples:
  local Compose   redis://localhost:6379/0
  Upstash (TLS)   rediss://default:<password>@<host>:6379      <- note the double "s"
"""
from __future__ import annotations

import logging
import os
import time
from typing import Optional

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.observability.metrics import REDIS_DEGRADED, REDIS_ERRORS

logger = logging.getLogger("vaultai.redis")

COOLDOWN_S = 15.0          # how long to skip Redis after a failure
CONNECT_TIMEOUT_S = 1.0    # a dead Redis must not stall requests for long
SOCKET_TIMEOUT_S = 1.0

# What a failed Redis call can raise. Callers catch exactly this, then call mark_down().
REDIS_ERRORS_TUPLE = (RedisError, OSError)

_client: Optional[Redis] = None
_client_url: str = ""
_injected: Optional[Redis] = None      # tests only (see use_client)
_down_until: float = 0.0


def get_redis() -> Optional[Redis]:
    """The shared client, or None when Redis is not configured or is in its cooldown.

    Cheap and synchronous: creating the client does not open a connection.
    """
    if _injected is not None:
        return _injected

    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return None
    if time.monotonic() < _down_until:
        return None

    global _client, _client_url
    if _client is None or _client_url != url:
        _client = Redis.from_url(
            url,
            decode_responses=True,                 # return str instead of bytes
            socket_connect_timeout=CONNECT_TIMEOUT_S,
            socket_timeout=SOCKET_TIMEOUT_S,
        )
        _client_url = url
    return _client


def mark_down(component: str, exc: BaseException) -> None:
    """Record a Redis failure and pause Redis use for COOLDOWN_S seconds."""
    global _down_until
    already_down = time.monotonic() < _down_until
    _down_until = time.monotonic() + COOLDOWN_S
    REDIS_ERRORS.labels(component).inc()
    REDIS_DEGRADED.set(1)
    if not already_down:                            # log once per outage, not once per request
        logger.warning(
            "Redis unavailable (%s: %s) - %s falls back to in-memory for %.0fs",
            type(exc).__name__, exc, component, COOLDOWN_S,
        )


def mark_up() -> None:
    """Call after a successful Redis operation."""
    REDIS_DEGRADED.set(0)


async def close_redis() -> None:
    """Close the connection pool (app shutdown)."""
    global _client, _client_url
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:                           # shutting down: nothing useful to do
            logger.debug("error while closing Redis", exc_info=True)
    _client, _client_url = None, ""


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------

def use_client(client: Optional[Redis]) -> None:
    """Force every caller to use `client` (e.g. fakeredis). Pass None to undo."""
    global _injected
    _injected = client


def reset() -> None:
    """Forget the client, any injection and any cooldown. Does not close connections."""
    global _client, _client_url, _injected, _down_until
    _client, _client_url, _injected, _down_until = None, "", None, 0.0
    REDIS_DEGRADED.set(0)

"""A small JSON cache: Redis when available, in-process memory otherwise.

    value = await cache_get("macro", "fred")          # None on a miss
    await cache_set("macro", "fred", {"a": 1}, ttl_s=3600)

Values must be JSON-serialisable (dicts, lists, numbers, strings).

Why two tiers
  * Redis is shared by every API instance and survives restarts.
  * The memory tier keeps the app fast and working when Redis is unset or down.
  * When Redis is healthy it is the only tier used, so there is one source of truth.

`cache` is a short fixed name such as "macro". It is used in the Redis key and as a
metric label, so it must never contain user input.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from app.core import redis as redis_core
from app.observability.metrics import CACHE_REQUESTS

logger = logging.getLogger("vaultai.cache")

_KEY_PREFIX = "vaultai:cache"
_MAX_MEMORY_ENTRIES = 1000

# full key -> (json text, expires_at on the monotonic clock)
_memory: dict[str, tuple[str, float]] = {}


def _full_key(cache: str, key: str) -> str:
    return f"{_KEY_PREFIX}:{cache}:{key}"


def _memory_get(full_key: str) -> Optional[str]:
    entry = _memory.get(full_key)
    if entry is None:
        return None
    text, expires_at = entry
    if time.monotonic() >= expires_at:
        _memory.pop(full_key, None)
        return None
    return text


def _memory_set(full_key: str, text: str, ttl_s: float) -> None:
    if len(_memory) >= _MAX_MEMORY_ENTRIES:         # drop expired entries first, then the oldest
        now = time.monotonic()
        for k in [k for k, (_, exp) in _memory.items() if exp <= now]:
            del _memory[k]
        while len(_memory) >= _MAX_MEMORY_ENTRIES:
            _memory.pop(next(iter(_memory)))
    _memory[full_key] = (text, time.monotonic() + ttl_s)


async def cache_get(cache: str, key: str) -> Optional[Any]:
    """The cached value, or None on a miss (also when the stored text is corrupt)."""
    full_key = _full_key(cache, key)
    text: Optional[str] = None

    client = redis_core.get_redis()
    if client is not None:
        try:
            text = await client.get(full_key)
            redis_core.mark_up()
        except redis_core.REDIS_ERRORS_TUPLE as exc:
            redis_core.mark_down("cache", exc)
            text = _memory_get(full_key)            # Redis just failed: try the local copy
    else:
        text = _memory_get(full_key)

    if text is None:
        CACHE_REQUESTS.labels(cache, "miss").inc()
        return None
    try:
        value = json.loads(text)
    except ValueError:
        logger.warning("cache %s: stored value is not valid JSON, treating as a miss", cache)
        CACHE_REQUESTS.labels(cache, "miss").inc()
        return None
    CACHE_REQUESTS.labels(cache, "hit").inc()
    return value


async def cache_set(cache: str, key: str, value: Any, ttl_s: int) -> None:
    """Store `value` for `ttl_s` seconds. Never raises because of Redis."""
    full_key = _full_key(cache, key)
    text = json.dumps(value)

    client = redis_core.get_redis()
    if client is not None:
        try:
            await client.set(full_key, text, ex=int(ttl_s))
            redis_core.mark_up()
            return
        except redis_core.REDIS_ERRORS_TUPLE as exc:
            redis_core.mark_down("cache", exc)
    _memory_set(full_key, text, ttl_s)


def clear_memory() -> None:
    """Empty the in-process tier (tests, or after a config change)."""
    _memory.clear()

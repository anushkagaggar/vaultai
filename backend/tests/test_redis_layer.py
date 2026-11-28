"""Tests for the Redis layer: core/redis.py, core/cache.py, middleware/ratelimit.py and the
market_api cache. Redis is simulated with fakeredis; one test points at a closed port to
exercise the real "Redis is down" path. No real Redis server is needed.

Prometheus counters never reset, so metric assertions compare before/after values.
"""
from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from fakeredis import aioredis as fake_aioredis
from fastapi import Depends, FastAPI
from prometheus_client import REGISTRY
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core import cache, redis as redis_core
from app.integrations import market_api
from app.middleware import ratelimit
from app.middleware.errors import http_exception_handler
from app.middleware.ratelimit import rate_limit

pytestmark = pytest.mark.asyncio


def sample(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def fake():
    """A fake Redis that every caller in the app will use for the duration of the test."""
    client = fake_aioredis.FakeRedis(decode_responses=True)
    await client.flushall()
    redis_core.use_client(client)
    yield client
    redis_core.use_client(None)
    await client.aclose()


class BrokenRedis:
    """Every operation fails the way a dead server would."""

    def pipeline(self, *args, **kwargs):
        raise RedisConnectionError("connection refused")

    async def get(self, *args, **kwargs):
        raise RedisConnectionError("connection refused")

    async def set(self, *args, **kwargs):
        raise RedisConnectionError("connection refused")

    async def expire(self, *args, **kwargs):
        raise RedisConnectionError("connection refused")


def make_app() -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)

    @app.get("/limited")
    async def limited(_: None = Depends(rate_limit)):
        return {"ok": True}

    @app.get("/other")
    async def other(_: None = Depends(rate_limit)):
        return {"ok": True}

    return app


async def get(path: str, ip: str = "10.0.0.1") -> httpx.Response:
    transport = httpx.ASGITransport(app=make_app(), client=(ip, 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.get(path)


async def burn(path: str, times: int, ip: str = "10.0.0.1") -> None:
    for _ in range(times):
        assert (await get(path, ip)).status_code == 200


# ---------------------------------------------------------------------------
# Rate limiter - in-memory path (Redis not configured)
# ---------------------------------------------------------------------------

async def test_requests_up_to_the_limit_pass_then_429_with_retry_after():
    await burn("/limited", ratelimit.RATE_LIMIT)

    blocked = await get("/limited")

    assert blocked.status_code == 429
    assert blocked.json() == {"detail": "Too many requests. Try later."}
    assert 1 <= int(blocked.headers["retry-after"]) <= ratelimit.WINDOW


async def test_each_route_has_its_own_counter():
    await burn("/limited", ratelimit.RATE_LIMIT)

    assert (await get("/limited")).status_code == 429
    assert (await get("/other")).status_code == 200


async def test_each_ip_has_its_own_counter():
    await burn("/limited", ratelimit.RATE_LIMIT, ip="10.0.0.1")

    assert (await get("/limited", ip="10.0.0.1")).status_code == 429
    assert (await get("/limited", ip="10.0.0.2")).status_code == 200


async def test_the_window_resets_after_it_expires():
    await burn("/limited", ratelimit.RATE_LIMIT)
    assert (await get("/limited")).status_code == 429

    for key, (count, _) in list(ratelimit._memory.items()):
        ratelimit._memory[key] = (count, 0.0)          # pretend the window ended long ago

    assert (await get("/limited")).status_code == 200


async def test_blocked_requests_are_counted_in_metrics():
    before = sample("vaultai_ratelimit_blocked_total", limiter="/limited")
    await burn("/limited", ratelimit.RATE_LIMIT)

    await get("/limited")
    await get("/limited")

    assert sample("vaultai_ratelimit_blocked_total", limiter="/limited") == before + 2


async def test_memory_counters_stay_bounded(monkeypatch):
    monkeypatch.setattr(ratelimit, "_MAX_MEMORY_KEYS", 5)
    for i in range(20):
        ratelimit._hit_memory(f"k{i}")
    for key, (count, _) in list(ratelimit._memory.items()):
        ratelimit._memory[key] = (count, 0.0)          # all expired
    ratelimit._hit_memory("one-more")                   # triggers the cleanup

    assert len(ratelimit._memory) < 5


async def test_error_handler_keeps_exception_headers():
    """Without this, the 429's Retry-After header would be dropped by errors.py."""
    app = FastAPI()
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)

    @app.get("/x")
    async def x():
        raise StarletteHTTPException(status_code=401, detail="no", headers={"WWW-Authenticate": "Bearer"})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as http:
        response = await http.get("/x")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


# ---------------------------------------------------------------------------
# Rate limiter - Redis path
# ---------------------------------------------------------------------------

async def test_counter_lives_in_redis_with_an_expiry(fake):
    await burn("/limited", 2)

    key = "vaultai:rl:/limited:10.0.0.1"
    assert await fake.get(key) == "2"
    assert 0 < await fake.ttl(key) <= ratelimit.WINDOW
    assert ratelimit._memory == {}                      # the memory tier is not used while Redis works


async def test_limit_is_enforced_through_redis_and_survives_a_process_restart(fake):
    await burn("/limited", ratelimit.RATE_LIMIT)

    ratelimit.reset()                                   # simulates a restart / a second instance
    blocked = await get("/limited")

    assert blocked.status_code == 429


async def test_a_counter_without_an_expiry_is_repaired(fake):
    """If a crash ever left a key without a TTL it would block that IP forever."""
    key = "vaultai:rl:/limited:10.0.0.1"
    await fake.set(key, 3)                              # no expiry
    assert await fake.ttl(key) == -1

    assert (await get("/limited")).status_code == 200   # count is now 4

    assert await fake.ttl(key) > 0


async def test_redis_failure_falls_back_to_memory_and_records_the_error():
    redis_core.use_client(BrokenRedis())
    errors_before = sample("vaultai_redis_errors_total", component="ratelimit")

    await burn("/limited", ratelimit.RATE_LIMIT)        # requests still succeed...
    blocked = await get("/limited")                     # ...and the limit still holds

    assert blocked.status_code == 429
    assert sample("vaultai_redis_errors_total", component="ratelimit") > errors_before
    assert sample("vaultai_redis_degraded") == 1


async def test_unreachable_redis_url_triggers_the_cooldown(monkeypatch):
    """The real failure path: a configured URL where nothing is listening."""
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    assert redis_core.get_redis() is not None

    assert (await get("/limited")).status_code == 200   # falls back, request is not broken

    assert redis_core.get_redis() is None               # cooling down: no more connect attempts
    assert (await get("/limited")).status_code == 200


async def test_redis_is_retried_after_the_cooldown(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    redis_core.mark_down("test", RuntimeError("boom"))
    assert redis_core.get_redis() is None

    monkeypatch.setattr(redis_core, "_down_until", 0.0)  # cooldown over

    assert redis_core.get_redis() is not None


async def test_no_redis_url_means_no_client(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert redis_core.get_redis() is None


async def test_mark_up_clears_the_degraded_gauge():
    redis_core.mark_down("test", RuntimeError("boom"))
    assert sample("vaultai_redis_degraded") == 1

    redis_core.mark_up()

    assert sample("vaultai_redis_degraded") == 0


# ---------------------------------------------------------------------------
# JSON cache
# ---------------------------------------------------------------------------

async def test_cache_miss_then_hit_in_memory():
    miss_before = sample("vaultai_cache_total", cache="t_mem", result="miss")
    hit_before = sample("vaultai_cache_total", cache="t_mem", result="hit")

    assert await cache.cache_get("t_mem", "k") is None
    await cache.cache_set("t_mem", "k", {"a": [1, 2]}, ttl_s=60)
    assert await cache.cache_get("t_mem", "k") == {"a": [1, 2]}

    assert sample("vaultai_cache_total", cache="t_mem", result="miss") == miss_before + 1
    assert sample("vaultai_cache_total", cache="t_mem", result="hit") == hit_before + 1


async def test_memory_entries_expire():
    await cache.cache_set("t_ttl", "k", 1, ttl_s=60)
    full = cache._full_key("t_ttl", "k")
    text, _ = cache._memory[full]
    cache._memory[full] = (text, 0.0)                   # expired

    assert await cache.cache_get("t_ttl", "k") is None
    assert full not in cache._memory


async def test_cache_uses_redis_when_available(fake):
    await cache.cache_set("t_redis", "k", {"x": 1}, ttl_s=120)

    full = cache._full_key("t_redis", "k")
    assert 0 < await fake.ttl(full) <= 120
    assert cache._memory == {}
    assert await cache.cache_get("t_redis", "k") == {"x": 1}


async def test_cache_is_shared_through_redis_but_not_through_memory(fake):
    await cache.cache_set("t_shared", "k", "v", ttl_s=60)

    cache.clear_memory()                                # "another instance" has an empty memory

    assert await cache.cache_get("t_shared", "k") == "v"


async def test_cache_falls_back_to_memory_when_redis_fails():
    redis_core.use_client(BrokenRedis())

    await cache.cache_set("t_down", "k", {"y": 2}, ttl_s=60)   # Redis fails -> stored locally
    value = await cache.cache_get("t_down", "k")               # Redis fails -> read locally

    assert value == {"y": 2}


async def test_corrupt_cached_text_counts_as_a_miss(fake):
    await fake.set(cache._full_key("t_bad", "k"), "{not json")

    assert await cache.cache_get("t_bad", "k") is None


async def test_memory_tier_is_bounded(monkeypatch):
    monkeypatch.setattr(cache, "_MAX_MEMORY_ENTRIES", 3)
    for i in range(10):
        await cache.cache_set("t_cap", str(i), i, ttl_s=60)

    assert len(cache._memory) <= 3
    assert await cache.cache_get("t_cap", "9") == 9     # the newest entry is kept


# ---------------------------------------------------------------------------
# market_api uses the cache
# ---------------------------------------------------------------------------

def _rates(rfr: float = 4.25, inflation: float = 2.3) -> market_api.MacroRates:
    return market_api.MacroRates(risk_free_rate_pct=rfr, inflation_pct=inflation, source="fred_live")


async def test_macro_rates_round_trip_through_the_cache():
    await market_api._store_macro(_rates())

    restored = await market_api._cached_macro()

    assert restored is not None
    assert (restored.risk_free_rate_pct, restored.inflation_pct) == (4.25, 2.3)


async def test_invalid_cached_macro_rates_are_ignored():
    await cache.cache_set("macro", "fred", {"unexpected": "shape"}, ttl_s=60)

    assert await market_api._cached_macro() is None


async def test_fetch_market_context_serves_cached_rates_without_calling_fred(monkeypatch, fake):
    monkeypatch.setenv("FRED_API_KEY", "k")
    await market_api._store_macro(_rates(4.25, 2.3))

    def no_network(*args, **kwargs):
        raise AssertionError("FRED must not be called when the cache has a value")

    monkeypatch.setattr(market_api.httpx, "AsyncClient", no_network)

    ctx = await market_api.fetch_market_context()

    assert ctx.freshness == "cached"
    assert ctx.risk_free_rate_pct == 4.25
    assert ctx.inflation_pct == 2.3

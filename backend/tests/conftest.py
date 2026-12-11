import sys
import os
import pytest
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
import pytest_asyncio

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(BASE_DIR)

from app.main import app
from app.database import get_db
from app.models.base import Base


TEST_DB_URL = "sqlite+aiosqlite:///./test.db"

engine = create_async_engine(TEST_DB_URL, future=True)

TestingSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False
)


async def override_get_db():
    async with TestingSessionLocal() as session:
        yield session


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(autouse=True)
def _no_real_redis(monkeypatch):
    """Tests never touch a real Redis, even if backend/.env sets REDIS_URL.

    Each test starts with Redis disabled, empty in-memory caches and empty rate-limit
    counters. A test that wants Redis injects fakeredis via app.core.redis.use_client().
    """
    from app.core import cache, redis as redis_core
    from app.middleware import ratelimit
    from app.observability import tracing

    monkeypatch.delenv("REDIS_URL", raising=False)
    # Same for Langfuse: tests must never send traces, even if backend/.env has real keys.
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    # V9: MCP write tools stay off in tests unless a test turns them on.
    monkeypatch.delenv("MCP_ENABLE_WRITES", raising=False)
    monkeypatch.delenv("MCP_ENABLE_DELETE", raising=False)
    redis_core.reset()
    cache.clear_memory()
    ratelimit.reset()
    tracing.reset()
    yield
    redis_core.reset()
    tracing.reset()


@pytest_asyncio.fixture(scope="session", autouse=True)
async def setup_db():

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    yield

    await engine.dispose()

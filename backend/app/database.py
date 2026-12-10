from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy import create_engine

from app.config import settings


_async_engine = None
_sync_engine = None


def get_async_engine():
    global _async_engine

    if _async_engine is None:
        _async_engine = create_async_engine(
            settings.DATABASE_URL,
            echo=False,
            future=True,
            # Neon closes connections when its compute suspends after a few idle minutes. Without these,
            # the first query after an idle spell gets a dead pooled connection ("connection is closed").
            pool_pre_ping=True,     # test each connection when it is taken from the pool; reconnect if dead
            pool_recycle=300,       # and never reuse one older than 5 minutes
        )

    return _async_engine


def get_sync_engine():
    global _sync_engine

    if _sync_engine is None:
        sync_url = settings.DATABASE_URL.replace(
            "postgresql+asyncpg",
            "postgresql+psycopg2"
        )

        _sync_engine = create_engine(
            sync_url,
            echo=False,
            future=True,
            pool_pre_ping=True,     # same reason as the async engine above
            pool_recycle=300,
        )

    return _sync_engine


AsyncSessionLocal = sessionmaker(
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db():
    engine = get_async_engine()

    AsyncSessionLocal.configure(bind=engine)

    async with AsyncSessionLocal() as session:
        yield session

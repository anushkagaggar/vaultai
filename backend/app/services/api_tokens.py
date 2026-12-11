"""Personal access tokens for the MCP gateway (V9).

A token looks like `vat_` + 43 random URL-safe characters (32 bytes from `secrets`). The database keeps
only its SHA-256 (a token is long and random, so a fast hash is enough; no salt or bcrypt needed) and
its first 12 characters, so the user can tell tokens apart in the UI.

`verify` is the only way a raw token becomes a user: it looks the hash up, refuses revoked, expired and
inactive-user tokens, and records last_used_at. It runs on every MCP call, so revoking a token stops
access at the very next call.
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api_token import ApiToken, utcnow
from app.models.user import User

TOKEN_PREFIX = "vat_"
PREFIX_CHARS = 12                 # "vat_" + 8, shown in the UI
MAX_ACTIVE_TOKENS = 10            # per user
DEFAULT_EXPIRY_DAYS = 30
MAX_EXPIRY_DAYS = 90
LAST_USED_EVERY = timedelta(minutes=1)   # write last_used_at at most this often per token


@dataclass(frozen=True)
class Principal:
    """Who an MCP call runs as. Built only by `verify`; tools never take a user id from the client."""
    token_id: int
    user_id: int
    scopes: frozenset[str]

    def can(self, scope: str) -> bool:
        return scope in self.scopes


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def looks_like_token(raw: Optional[str]) -> bool:
    return bool(raw) and raw.startswith(TOKEN_PREFIX) and 20 <= len(raw) <= 100


async def create(db: AsyncSession, *, user_id: int, name: str, write: bool, expires_in_days: int) -> tuple[ApiToken, str]:
    """Create a token. Returns (row, raw token); the raw token is never stored and cannot be shown again."""
    raw = new_token()
    now = utcnow()
    row = ApiToken(
        user_id=user_id,
        name=name,
        token_hash=hash_token(raw),
        prefix=raw[:PREFIX_CHARS],
        scopes="read write" if write else "read",
        created_at=now,
        expires_at=now + timedelta(days=expires_in_days),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row, raw


async def active_count(db: AsyncSession, user_id: int) -> int:
    now = utcnow()
    rows = (await db.execute(
        select(ApiToken.id).where(
            ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None), ApiToken.expires_at > now,
        )
    )).all()
    return len(rows)


async def list_for(db: AsyncSession, user_id: int) -> list[ApiToken]:
    return list((await db.execute(
        select(ApiToken).where(ApiToken.user_id == user_id).order_by(ApiToken.created_at.desc(), ApiToken.id.desc())
    )).scalars())


async def revoke(db: AsyncSession, *, user_id: int, token_id: int) -> bool:
    """Revoke one of the user's tokens. False when there is no such token of theirs (or it was already revoked)."""
    result = await db.execute(
        update(ApiToken)
        .where(ApiToken.id == token_id, ApiToken.user_id == user_id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    await db.commit()
    return result.rowcount == 1


async def verify(db: AsyncSession, raw: Optional[str], *, now: Optional[datetime] = None) -> Optional[Principal]:
    """The principal for a raw token, or None if it is unknown, revoked, expired or its user is inactive."""
    if not looks_like_token(raw):
        return None
    now = now or utcnow()
    row = (await db.execute(
        select(ApiToken, User.is_active)
        .join(User, User.id == ApiToken.user_id)
        .where(ApiToken.token_hash == hash_token(raw))
    )).first()
    if row is None:
        return None
    token, user_active = row
    if token.revoked_at is not None or token.expires_at <= now or user_active is False:
        return None
    principal = Principal(token_id=token.id, user_id=token.user_id, scopes=token.scope_set)   # before commit expires the row
    if token.last_used_at is None or now - token.last_used_at >= LAST_USED_EVERY:
        await db.execute(update(ApiToken).where(ApiToken.id == token.id).values(last_used_at=now))
        await db.commit()
    return principal

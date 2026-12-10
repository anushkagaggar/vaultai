"""Personal access tokens for MCP clients (V9).

    POST   /tokens        {"name", "write": false, "expires_in_days": 30}  create; the token is in this reply ONLY
    GET    /tokens        the user's tokens (never the token itself: prefix, scopes, dates, status)
    DELETE /tokens/{id}   revoke; the next MCP call with that token is refused

These routes need the normal login (JWT). An MCP token cannot manage tokens: get_current_user only
accepts JWTs, so a leaked `vat_` token cannot mint more tokens or un-revoke itself.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.middleware.auth import get_current_user
from app.models.api_token import ApiToken, utcnow
from app.services import api_tokens

router = APIRouter(prefix="/tokens", tags=["Tokens"])


class TokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    write: bool = False
    expires_in_days: int = Field(default=api_tokens.DEFAULT_EXPIRY_DAYS, ge=1, le=api_tokens.MAX_EXPIRY_DAYS)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("name must not be blank")
        return v


class TokenOut(BaseModel):
    id: int
    name: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: Optional[datetime]
    expires_at: datetime
    revoked_at: Optional[datetime]
    status: Literal["active", "expired", "revoked"]


class TokenCreated(TokenOut):
    token: str          # shown once


def _out(row: ApiToken) -> dict:
    if row.revoked_at is not None:
        status = "revoked"
    elif row.expires_at <= utcnow():
        status = "expired"
    else:
        status = "active"
    return {
        "id": row.id, "name": row.name, "prefix": row.prefix, "scopes": sorted(row.scope_set),
        "created_at": row.created_at, "last_used_at": row.last_used_at, "expires_at": row.expires_at,
        "revoked_at": row.revoked_at, "status": status,
    }


@router.post("", response_model=TokenCreated, status_code=201)
async def create_token(body: TokenCreate, db: AsyncSession = Depends(get_db), user=Depends(get_current_user)):
    if await api_tokens.active_count(db, user.id) >= api_tokens.MAX_ACTIVE_TOKENS:
        raise HTTPException(status_code=409, detail=f"You already have {api_tokens.MAX_ACTIVE_TOKENS} active tokens. Revoke one first.")
    row, raw = await api_tokens.create(
        db, user_id=user.id, name=body.name, write=body.write, expires_in_days=body.expires_in_days,
    )
    return {**_out(row), "token": raw}


@router.get("", response_model=list[TokenOut])
async def list_tokens(db: AsyncSession = Depends(get_db), user=Depends(get_current_user)):
    return [_out(row) for row in await api_tokens.list_for(db, user.id)]


@router.delete("/{token_id}", status_code=204)
async def revoke_token(token_id: int, db: AsyncSession = Depends(get_db), user=Depends(get_current_user)):
    if not await api_tokens.revoke(db, user_id=user.id, token_id=token_id):
        raise HTTPException(status_code=404, detail="Token not found")   # also for other users' ids

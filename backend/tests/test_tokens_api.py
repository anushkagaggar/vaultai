"""V9 /tokens routes: create shows the token once, list never shows it, revoke is per user, limits, and an MCP
token cannot manage tokens (only the login JWT can)."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import httpx
import pytest

from app.main import app
from app.services import api_tokens

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def api():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def login(client) -> dict:
    email = f"{uuid.uuid4().hex[:10]}@test.com"
    response = await client.post("/auth/register", json={"email": email, "password": "Test12345"})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_create_list_revoke(monkeypatch):
    async with api() as client:
        me = await login(client)
        created = await client.post("/tokens", json={"name": "  Claude   Desktop "}, headers=me)
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["token"].startswith("vat_") and body["token"].startswith(body["prefix"])
        assert body["name"] == "Claude Desktop" and body["scopes"] == ["read"] and body["status"] == "active"

        listed = (await client.get("/tokens", headers=me)).json()
        assert [t["id"] for t in listed] == [body["id"]]
        assert "token" not in listed[0] and body["token"] not in str(listed)

        assert (await client.delete(f"/tokens/{body['id']}", headers=me)).status_code == 204
        assert (await client.get("/tokens", headers=me)).json()[0]["status"] == "revoked"
        assert (await client.delete(f"/tokens/{body['id']}", headers=me)).status_code == 404   # already revoked


async def test_write_scope_and_expiry_bounds():
    async with api() as client:
        me = await login(client)
        body = (await client.post("/tokens", json={"name": "w", "write": True, "expires_in_days": 7}, headers=me)).json()
        assert body["scopes"] == ["read", "write"]
        for bad in ({"name": ""}, {"name": "   "}, {"name": "x", "expires_in_days": 0},
                    {"name": "x", "expires_in_days": api_tokens.MAX_EXPIRY_DAYS + 1}, {"name": "x" * 61}):
            assert (await client.post("/tokens", json=bad, headers=me)).status_code == 422, bad


async def test_cannot_see_or_revoke_another_users_token():
    async with api() as client:
        me, other = await login(client), await login(client)
        mine = (await client.post("/tokens", json={"name": "mine"}, headers=me)).json()
        assert (await client.get("/tokens", headers=other)).json() == []
        assert (await client.delete(f"/tokens/{mine['id']}", headers=other)).status_code == 404
        assert (await client.get("/tokens", headers=me)).json()[0]["status"] == "active"


async def test_active_token_limit(monkeypatch):
    monkeypatch.setattr(api_tokens, "MAX_ACTIVE_TOKENS", 2)
    async with api() as client:
        me = await login(client)
        first = (await client.post("/tokens", json={"name": "1"}, headers=me)).json()
        await client.post("/tokens", json={"name": "2"}, headers=me)
        assert (await client.post("/tokens", json={"name": "3"}, headers=me)).status_code == 409
        await client.delete(f"/tokens/{first['id']}", headers=me)
        assert (await client.post("/tokens", json={"name": "3"}, headers=me)).status_code == 201


async def test_an_mcp_token_cannot_manage_tokens():
    async with api() as client:
        me = await login(client)
        raw = (await client.post("/tokens", json={"name": "x"}, headers=me)).json()["token"]
        as_token = {"Authorization": f"Bearer {raw}"}
        assert (await client.get("/tokens", headers=as_token)).status_code == 401
        assert (await client.post("/tokens", json={"name": "y"}, headers=as_token)).status_code == 401
        assert (await client.get("/tokens")).status_code in (401, 403)

"""V7 feedback thumbs: PUT/GET /feedback/{plan|insight}/{id}, ownership, one row per user and answer, and the
Langfuse score (a fake client records it; no network)."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
from sqlalchemy import func, select

from app.database import get_db
from app.main import app
from app.models.execution import InsightExecution
from app.models.feedback import Feedback
from app.models.insight import Insight
from app.models.plan import Plan
from app.models.user import User
from app.observability import tracing

pytestmark = pytest.mark.asyncio


class FakeLangfuse:
    def __init__(self, trace_id="a" * 32):
        self.trace_id = trace_id
        self.scores = []

    def get_current_trace_id(self):
        return self.trace_id

    def create_score(self, **kwargs):
        self.scores.append(kwargs)


@asynccontextmanager
async def api():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@asynccontextmanager
async def db_session():
    generator = app.dependency_overrides[get_db]()
    session = await generator.__anext__()
    try:
        yield session
    finally:
        await generator.aclose()


async def new_user(client) -> tuple[dict, int]:
    email = f"{uuid.uuid4().hex[:10]}@test.com"
    response = await client.post("/auth/register", json={"email": email, "password": "Test12345"})
    assert response.status_code == 200, response.text
    async with db_session() as db:
        user_id = (await db.execute(select(User.id).where(User.email == email))).scalar_one()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}, user_id


async def add_plan(user_id: int, trace_id: str | None = "b" * 32) -> int:
    async with db_session() as db:
        plan = Plan(user_id=user_id, plan_type="budget", source_hash=uuid.uuid4().hex, pipeline_version="t",
                    status="success", degraded=False, explanation="You save Rs. 12,000 a month.", trace_id=trace_id)
        db.add(plan)
        await db.commit()
        await db.refresh(plan)
        return plan.id


async def add_insight(user_id: int, trace_id: str = "c" * 32) -> int:
    async with db_session() as db:
        execution = InsightExecution(user_id=user_id, insight_type="trends", status="success",
                                     source_hash=uuid.uuid4().hex, trace_id=trace_id)
        db.add(execution)
        await db.commit()
        await db.refresh(execution)
        insight = Insight(user_id=user_id, type="trends", summary="Spending is up.", metrics={},
                          execution_id=execution.id, source_hash=uuid.uuid4().hex)
        db.add(insight)
        await db.commit()
        await db.refresh(insight)
        return insight.id


async def rows_for(user_id: int) -> int:
    async with db_session() as db:
        return (await db.execute(select(func.count()).select_from(Feedback).where(Feedback.user_id == user_id))).scalar_one()


async def test_feedback_requires_login():
    async with api() as client:
        responses = [await client.get("/feedback/plan/1"), await client.put("/feedback/plan/1", json={"rating": "up"})]
    assert all(r.status_code in (401, 403) for r in responses)


async def test_vote_then_change_keeps_one_row():
    async with api() as client:
        headers, user_id = await new_user(client)
        plan_id = await add_plan(user_id)
        assert (await client.get(f"/feedback/plan/{plan_id}", headers=headers)).json()["rating"] is None

        up = await client.put(f"/feedback/plan/{plan_id}", json={"rating": "up"}, headers=headers)
        assert up.status_code == 200 and up.json()["rating"] == "up"
        down = await client.put(f"/feedback/plan/{plan_id}", json={"rating": "down", "comment": "  numbers look off  "},
                                headers=headers)
        assert down.json()["rating"] == "down" and down.json()["comment"] == "numbers look off"
        assert (await client.get(f"/feedback/plan/{plan_id}", headers=headers)).json()["rating"] == "down"
    assert await rows_for(user_id) == 1


async def test_other_users_answers_are_404():
    async with api() as client:
        owner_headers, owner_id = await new_user(client)
        other_headers, _ = await new_user(client)
        plan_id = await add_plan(owner_id)
        insight_id = await add_insight(owner_id)
        for path in (f"/feedback/plan/{plan_id}", f"/feedback/insight/{insight_id}", "/feedback/plan/999999"):
            assert (await client.put(path, json={"rating": "up"}, headers=other_headers)).status_code == 404
            assert (await client.get(path, headers=other_headers)).status_code == 404
        assert (await client.put(f"/feedback/plan/{plan_id}", json={"rating": "up"}, headers=owner_headers)).status_code == 200


async def test_bad_input_is_422():
    async with api() as client:
        headers, user_id = await new_user(client)
        plan_id = await add_plan(user_id)
        bad = [
            await client.put(f"/feedback/plan/{plan_id}", json={"rating": "meh"}, headers=headers),
            await client.put(f"/feedback/expense/{plan_id}", json={"rating": "up"}, headers=headers),
            await client.put(f"/feedback/plan/{plan_id}", json={"rating": "up", "comment": "x" * 501}, headers=headers),
        ]
    assert [r.status_code for r in bad] == [422, 422, 422]


async def test_vote_is_sent_to_langfuse_on_the_answers_trace():
    fake = FakeLangfuse()
    tracing.use_client(fake)
    async with api() as client:
        headers, user_id = await new_user(client)
        plan_id = await add_plan(user_id, trace_id="b" * 32)
        insight_id = await add_insight(user_id, trace_id="c" * 32)
        first = await client.put(f"/feedback/plan/{plan_id}", json={"rating": "up"}, headers=headers)
        await client.put(f"/feedback/plan/{plan_id}",
                         json={"rating": "down", "comment": "wrong, mail me at someone@example.com"}, headers=headers)
        await client.put(f"/feedback/insight/{insight_id}", json={"rating": "up"}, headers=headers)

    assert first.json()["sent_to_langfuse"] is True
    plan_up, plan_down, insight_up = fake.scores
    assert plan_up["trace_id"] == "b" * 32 and plan_up["value"] == 1 and plan_up["data_type"] == "BOOLEAN"
    assert plan_down["value"] == 0 and plan_down["score_id"] == plan_up["score_id"]     # overwritten, not added
    assert "someone@example.com" not in plan_down["comment"]
    assert insight_up["trace_id"] == "c" * 32 and insight_up["name"] == "user_feedback"


async def test_answer_without_a_trace_is_saved_but_not_sent():
    fake = FakeLangfuse()
    tracing.use_client(fake)
    async with api() as client:
        headers, user_id = await new_user(client)
        plan_id = await add_plan(user_id, trace_id=None)
        response = await client.put(f"/feedback/plan/{plan_id}", json={"rating": "up"}, headers=headers)
    assert response.status_code == 200 and response.json()["sent_to_langfuse"] is False
    assert fake.scores == [] and await rows_for(user_id) == 1


async def test_current_trace_id_is_none_when_tracing_is_off():
    assert tracing.current_trace_id() is None
    tracing.use_client(FakeLangfuse("d" * 32))
    assert tracing.current_trace_id() == "d" * 32

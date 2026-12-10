"""Thumbs up / down on AI answers (V7).

    PUT  /feedback/{target_type}/{target_id}   {"rating": "up" | "down", "comment": "..."}   give or change a vote
    GET  /feedback/{target_type}/{target_id}   the user's current vote, or {"rating": null}

target_type is "plan" (a plan's explanation; target_id = plans.id) or "insight" (target_id = insights.id, the
artifact_id the frontend has). The browser never sends a trace id: the server looks up the answer, checks it
belongs to the user (404 otherwise, so ids of other users' answers cannot be probed) and takes the trace id
stored with it. The vote is saved in the feedback table first; sending it to Langfuse is best effort.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.middleware.auth import get_current_user
from app.models.execution import InsightExecution
from app.models.feedback import Feedback
from app.models.insight import Insight
from app.models.plan import Plan
from app.observability import tracing

router = APIRouter(prefix="/feedback", tags=["Feedback"])

Target = Literal["plan", "insight"]
MAX_COMMENT_CHARS = 500


class FeedbackIn(BaseModel):
    rating: Literal["up", "down"]
    comment: Optional[str] = Field(default=None, max_length=MAX_COMMENT_CHARS)


class FeedbackOut(BaseModel):
    target_type: Target
    target_id: int
    rating: Optional[Literal["up", "down"]]
    comment: Optional[str] = None
    sent_to_langfuse: bool = False


async def _answer_trace_id(db: AsyncSession, user_id: int, target_type: str, target_id: int) -> Optional[str]:
    """The answer's trace id. Raises 404 if the answer does not exist or is not the user's."""
    if target_type == "plan":
        row = (await db.execute(
            select(Plan.trace_id).where(Plan.user_id == user_id, Plan.id == target_id)
        )).first()
    else:
        row = (await db.execute(
            select(InsightExecution.trace_id)
            .select_from(Insight)
            .outerjoin(InsightExecution, InsightExecution.id == Insight.execution_id)
            .where(Insight.user_id == user_id, Insight.id == target_id)
        )).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"{target_type} not found")
    return row[0]


def _out(fb: Optional[Feedback], target_type: str, target_id: int, sent: bool = False) -> FeedbackOut:
    if fb is None:
        return FeedbackOut(target_type=target_type, target_id=target_id, rating=None)
    return FeedbackOut(target_type=target_type, target_id=target_id, rating="up" if fb.rating > 0 else "down",
                       comment=fb.comment, sent_to_langfuse=sent)


async def _current(db: AsyncSession, user_id: int, target_type: str, target_id: int) -> Optional[Feedback]:
    return (await db.execute(
        select(Feedback).where(Feedback.user_id == user_id, Feedback.target_type == target_type,
                               Feedback.target_id == target_id)
    )).scalar_one_or_none()


@router.get("/{target_type}/{target_id}", response_model=FeedbackOut)
async def get_feedback(target_type: Target, target_id: int, db: AsyncSession = Depends(get_db),
                       user=Depends(get_current_user)):
    await _answer_trace_id(db, user.id, target_type, target_id)          # 404 for answers that are not the user's
    return _out(await _current(db, user.id, target_type, target_id), target_type, target_id)


@router.put("/{target_type}/{target_id}", response_model=FeedbackOut)
async def put_feedback(target_type: Target, target_id: int, body: FeedbackIn, db: AsyncSession = Depends(get_db),
                       user=Depends(get_current_user)):
    trace_id = await _answer_trace_id(db, user.id, target_type, target_id)
    comment = (body.comment or "").strip() or None
    rating = 1 if body.rating == "up" else -1

    fb = await _current(db, user.id, target_type, target_id)
    if fb is None:
        fb = Feedback(user_id=user.id, target_type=target_type, target_id=target_id)
        db.add(fb)
    fb.rating, fb.comment, fb.trace_id = rating, comment, trace_id
    try:
        await db.commit()
    except IntegrityError:
        # Two clicks at once both inserted: keep the row that won and apply this vote to it.
        await db.rollback()
        fb = await _current(db, user.id, target_type, target_id)
        fb.rating, fb.comment, fb.trace_id = rating, comment, trace_id
        await db.commit()
    await db.refresh(fb)

    sent = False
    if trace_id:
        # Stable per (user, answer): a changed vote overwrites the same Langfuse score.
        sent = tracing.score_feedback(trace_id, f"feedback-{fb.id}", rating > 0, comment)
    return _out(fb, target_type, target_id, sent)

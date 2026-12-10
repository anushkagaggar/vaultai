from sqlalchemy import CheckConstraint, Column, DateTime, Integer, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.models.base import Base

FEEDBACK_TARGETS = ("plan", "insight")


class Feedback(Base):
    """A user's thumbs up/down on an AI answer: a plan's explanation or an insight.

    One row per (user, target): voting again changes the row instead of adding one. Kept in our database
    first (the source of truth, and labelled data for later work), and also sent to Langfuse as the score
    "user_feedback" on the trace that produced the answer, when tracing is on.
    """

    __tablename__ = "feedback"

    id          = Column(Integer, primary_key=True)
    user_id     = Column(Integer, nullable=False, index=True)
    target_type = Column(String(20), nullable=False)      # "plan" | "insight"
    target_id   = Column(Integer, nullable=False)         # plans.id | insights.id
    rating      = Column(SmallInteger, nullable=False)    # 1 = thumbs up, -1 = thumbs down
    comment     = Column(Text, nullable=True)             # optional, at most 500 characters
    trace_id    = Column(String(32), nullable=True)       # the answer's Langfuse trace, when it had one
    created_at  = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at  = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "target_type", "target_id", name="uq_feedback_user_target"),
        CheckConstraint("rating IN (1, -1)", name="ck_feedback_rating"),
        CheckConstraint("target_type IN ('plan', 'insight')", name="ck_feedback_target_type"),
    )

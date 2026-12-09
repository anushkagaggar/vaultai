"""V5 bill scanner tables.

BillUpload       one uploaded bill and its extracted draft. The original file is NEVER stored
                 (only its SHA-256, to detect duplicates), and neither is the text read from it.
CategoryFeedback every time the user changes a suggested category on the review screen.
                 This is the training data for the V8 category classifier.
"""
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)

from app.models.base import Base

BILL_STATUSES = ("processing", "ready", "confirmed", "failed")

STALE_AFTER = timedelta(seconds=120)       # a bill still "processing" after this is treated as failed
STALE_MESSAGE = "Processing took too long and was stopped. Please upload the bill again."


def is_stale(status: str, started: Optional[datetime], now: datetime) -> bool:
    """True when a bill has been 'processing' for too long (its worker died, e.g. the Space restarted).

    One rule for both readers: routes/bills.py marks such a bill failed, and the read-only
    bill_status tool reports it as failed without writing. Timestamps are naive UTC.
    """
    return status == "processing" and started is not None and now - started > STALE_AFTER


class BillUpload(Base):
    __tablename__ = "bill_uploads"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # processing -> ready (draft shown to the user) -> confirmed (expenses created); or failed
    status = Column(String(20), nullable=False, default="processing", server_default="processing")

    original_filename = Column(String(255), nullable=False)   # sanitised, for display only
    file_hash = Column(String(64), nullable=False)             # sha256 hex of the uploaded bytes
    content_type = Column(String(50), nullable=False)          # sniffed from the file's bytes

    page_count = Column(Integer)
    source = Column(String(20))                                # "pdf_text" (text layer) or "vision" (read from images)
    extracted = Column(JSON)                                   # the BillDraft shown on the review screen
    error = Column(String(500))                                # user-safe reason when status == "failed"

    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "file_hash", name="uq_bill_user_hash"),
        CheckConstraint(
            "status IN ('processing', 'ready', 'confirmed', 'failed')",
            name="check_bill_status",
        ),
        Index("idx_bill_user_created", "user_id", "created_at"),
    )


class CategoryFeedback(Base):
    __tablename__ = "category_feedback"

    id = Column(Integer, primary_key=True, index=True)

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    text = Column(String(255), nullable=False)        # what the category was predicted from
    predicted = Column(String(100))                   # what the model suggested
    final = Column(String(100), nullable=False)       # what the user chose
    source = Column(String(20), nullable=False, default="bill", server_default="bill")

    bill_id = Column(
        Integer,
        ForeignKey("bill_uploads.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime, server_default=func.now())

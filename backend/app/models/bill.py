"""V5 bill scanner tables.

BillUpload       one uploaded bill and its extracted draft. The original file is NEVER stored
                 (only its SHA-256, to detect duplicates); the OCR text is cleared on confirm.
CategoryFeedback every time the user changes a suggested category on the review screen.
                 This is the training data for the V8 category classifier.
"""
from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)

from app.models.base import Base

BILL_STATUSES = ("processing", "ready", "confirmed", "failed")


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
    source = Column(String(20))                                # "pdf_text" (no OCR needed) or "ocr"
    ocr_text = Column(Text)                                    # cleared when the bill is confirmed
    ocr_confidence = Column(Float)                             # 0-100 mean word confidence; None for PDF text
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

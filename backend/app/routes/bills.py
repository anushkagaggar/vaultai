"""Bill scanner API (V5).

    POST   /bills/upload        upload a PDF/JPG/PNG/WEBP; returns at once, processing continues
    GET    /bills               your bills, newest first
    GET    /bills/{id}          one bill; poll this until status is "ready" or "failed"
    POST   /bills/{id}/confirm  turn the (edited) draft into real expenses
    DELETE /bills/{id}          remove a bill

Nothing becomes an expense until /confirm. The original file is never stored: it lives in
memory while it is processed, and only its SHA-256 hash is kept (to detect re-uploads).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import UTC, date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.categories import category_key
from app.core.files import safe_filename
from app.database import get_db
from app.middleware.auth import get_current_user
from app.middleware.ratelimit import rate_limit
from app.models.bill import BillUpload, CategoryFeedback
from app.models.expense import Expense
from app.models.user import User
from app.observability.metrics import BILL_PROCESSING_SECONDS, BILLS_PROCESSED
from app.schemas.bill import BillConfirm, BillDraft, BillOut
from app.services.bill_extractor import ExtractionFailed, extract_bill
from app.services.ocr import BillProcessingError, extract_text, sniff_type

logger = logging.getLogger("vaultai.bills")

router = APIRouter(prefix="/bills", tags=["bills"])

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
STALE_AFTER = timedelta(seconds=120)       # a bill still "processing" after this is marked failed
LIST_LIMIT = 50

GENERIC_FAILURE = "Something went wrong while reading this bill. Please try again."
STALE_MESSAGE = "Processing took too long and was stopped. Please upload the bill again."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_out(bill: BillUpload, duplicate: bool = False) -> BillOut:
    draft: Optional[BillDraft] = None
    if bill.extracted and bill.status in ("ready", "confirmed"):
        try:
            draft = BillDraft.model_validate(bill.extracted)
        except Exception:                           # a draft saved by an older version of the code
            logger.warning("bill %s has an unreadable stored draft", bill.id)
    return BillOut(
        id=bill.id,
        status=bill.status,
        original_filename=bill.original_filename,
        content_type=bill.content_type,
        page_count=bill.page_count,
        source=bill.source,
        ocr_confidence=bill.ocr_confidence,
        draft=draft,
        error=bill.error,
        created_at=bill.created_at,
        duplicate=duplicate,
    )


def _expire_if_stale(bill: BillUpload) -> bool:
    """Mark a long-stuck 'processing' bill as failed (the worker died, e.g. the Space restarted)."""
    if bill.status != "processing":
        return False
    started = bill.updated_at or bill.created_at
    if started is None:
        return False
    now = datetime.now(UTC).replace(tzinfo=None)        # DB timestamps are naive UTC
    if now - started > STALE_AFTER:
        bill.status = "failed"
        bill.error = STALE_MESSAGE
        return True
    return False


async def _get_owned(db: AsyncSession, bill_id: int, user_id: int) -> BillUpload:
    result = await db.execute(
        select(BillUpload).where(BillUpload.id == bill_id, BillUpload.user_id == user_id)
    )
    bill = result.scalar_one_or_none()
    if bill is None:                                    # 404 for other users' bills too: never reveal they exist
        raise HTTPException(status_code=404, detail="Bill not found")
    return bill


# ---------------------------------------------------------------------------
# Background processing
# ---------------------------------------------------------------------------

async def process_bill(bill_id: int, content: bytes, mime: str, maker: async_sessionmaker) -> None:
    """Read the file, extract a draft, save the result. Never raises: failures are stored on the bill."""
    started = time.perf_counter()
    source = "none"
    outcome = "failed"

    async with maker() as session:
        bill = await session.get(BillUpload, bill_id)
        if bill is None:                                # deleted while queued
            return
        try:
            extracted = await asyncio.to_thread(extract_text, content, mime)    # CPU-heavy: off the event loop
            source = extracted.source
            bill.page_count = extracted.pages
            bill.source = extracted.source
            bill.ocr_confidence = extracted.confidence
            bill.ocr_text = extracted.text

            draft = await extract_bill(
                extracted.text, date.today(), confidence=extracted.confidence, source=extracted.source
            )
            bill.extracted = draft.model_dump(mode="json")
            bill.status = "ready"
            bill.error = None
            outcome = "ready"

        except (BillProcessingError, ExtractionFailed) as exc:
            bill.status = "failed"
            bill.error = str(exc)[:500]
            logger.info("bill %s failed: %s", bill_id, exc)
        except Exception:
            bill.status = "failed"
            bill.error = GENERIC_FAILURE
            logger.exception("bill %s crashed while processing", bill_id)

        try:
            await session.commit()
        except Exception:                               # e.g. the user deleted the bill meanwhile
            logger.warning("could not save the result for bill %s", bill_id, exc_info=True)
            outcome = "failed"

    BILLS_PROCESSED.labels(outcome, source).inc()
    BILL_PROCESSING_SECONDS.labels(source).observe(time.perf_counter() - started)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/upload", response_model=BillOut)
async def upload_bill(
    response: Response,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    _: None = Depends(rate_limit),
):
    # Read at most one byte over the limit, so a huge upload cannot fill memory.
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="The file is empty")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"The file is too large (limit {MAX_UPLOAD_BYTES // 1024 // 1024} MB)")

    mime = sniff_type(content)                          # from the bytes, not the browser's claim
    if mime is None:
        raise HTTPException(status_code=415, detail="Unsupported file. Upload a PDF, JPG, PNG or WEBP.")

    digest = hashlib.sha256(content).hexdigest()

    existing = (await db.execute(
        select(BillUpload).where(BillUpload.user_id == user.id, BillUpload.file_hash == digest)
    )).scalar_one_or_none()
    if existing is not None:
        if _expire_if_stale(existing):
            await db.commit()
        if existing.status != "failed":
            return to_out(existing, duplicate=True)     # same bill uploaded again: show the earlier result
        await db.delete(existing)                       # a failed attempt cannot be retried (the file was not kept): start fresh
        await db.flush()

    bill = BillUpload(
        user_id=user.id,
        status="processing",
        original_filename=safe_filename(file.filename, default="bill"),
        file_hash=digest,
        content_type=mime,
    )
    db.add(bill)
    try:
        await db.commit()
    except IntegrityError:                              # two identical uploads raced: the other one won
        await db.rollback()
        winner = (await db.execute(
            select(BillUpload).where(BillUpload.user_id == user.id, BillUpload.file_hash == digest)
        )).scalar_one_or_none()
        if winner is None:
            raise HTTPException(status_code=409, detail="Could not save this upload. Please try again.")
        return to_out(winner, duplicate=True)
    await db.refresh(bill)

    # The background task needs its own database session (the request's one closes with the response).
    maker = async_sessionmaker(bind=db.bind, expire_on_commit=False)
    background.add_task(process_bill, bill.id, content, mime, maker)

    response.status_code = 202
    return to_out(bill)


@router.get("", response_model=list[BillOut])
@router.get("/", response_model=list[BillOut], include_in_schema=False)
async def list_bills(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(BillUpload)
        .where(BillUpload.user_id == user.id)
        .order_by(BillUpload.created_at.desc(), BillUpload.id.desc())
        .limit(LIST_LIMIT)
    )
    bills = result.scalars().all()
    if any([_expire_if_stale(b) for b in bills]):
        await db.commit()
    return [to_out(b) for b in bills]


@router.get("/{bill_id}", response_model=BillOut)
async def get_bill(
    bill_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    bill = await _get_owned(db, bill_id, user.id)
    if _expire_if_stale(bill):
        await db.commit()
    return to_out(bill)


@router.post("/{bill_id}/confirm")
async def confirm_bill(
    bill_id: int,
    body: BillConfirm,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Create expenses from the rows the user reviewed. All rows are saved together or not at all."""
    bill = await _get_owned(db, bill_id, user.id)
    if bill.status != "ready":
        raise HTTPException(status_code=409, detail="Only a bill that is ready for review can be confirmed")

    merchant = body.merchant or ((bill.extracted or {}).get("merchant"))
    created: list[Expense] = []

    for row in body.expenses:
        expense = Expense(
            user_id=user.id,
            amount=round(row.amount, 2),
            category=row.category.lower(),              # same stored form as routes/expenses.py
            description=row.description,
            expense_date=row.expense_date or date.today(),
            extra_data={"source": "bill", "bill_id": bill.id, "merchant": merchant},
        )
        db.add(expense)
        created.append(expense)

        # Record corrections: this is the training data for the V8 category classifier.
        text = (row.description or merchant or "")[:255]
        if text and row.predicted_category and category_key(row.predicted_category) != category_key(row.category):
            db.add(CategoryFeedback(
                user_id=user.id,
                text=text,
                predicted=row.predicted_category,
                final=row.category,
                source="bill",
                bill_id=bill.id,
            ))

    bill.status = "confirmed"
    bill.ocr_text = None                                # the raw text is no longer needed
    await db.flush()                                    # assigns the new expense ids
    ids = [e.id for e in created]
    await db.commit()

    return {"created": len(ids), "expense_ids": ids}


@router.delete("/{bill_id}", status_code=204)
async def delete_bill(
    bill_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    bill = await _get_owned(db, bill_id, user.id)
    await db.delete(bill)
    await db.commit()
    return None

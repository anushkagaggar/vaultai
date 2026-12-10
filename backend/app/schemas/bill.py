"""Schemas for the V5 bill scanner.

Two layers on purpose:
  * ExtractedBill / ExtractedItem  - what the LLM returned. LENIENT: numbers may arrive as
    "₹1,200.50", dates in several formats, fields may be null. We never trust model output.
  * BillDraft / BillItem           - the CLEANED draft shown to the user. Strict and safe to store.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------
# Lenient parsing helpers (used on LLM output only)
# ---------------------------------------------------------------------------

# "99.50", or a bare ".5" that does not follow a letter/digit (so the full stop in "Rs.99.50" is not a decimal point).
_NUMBER = re.compile(r"-?(?:\d+(?:\.\d+)?|(?<![A-Za-z0-9])\.\d+)")
_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%d/%m/%y", "%d-%m-%y")


def to_number(value: Any) -> Optional[float]:
    """'₹1,200.50' -> 1200.5; 12 -> 12.0; None / 'n/a' / True -> None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        # Take the first real number in the text. "Rs. 99" must give 99, not 0.99 from the stray full stop.
        text = value.replace(",", "")
        match = _NUMBER.search(text)
        if match is None:
            return None
        number = float(match.group())
    else:
        return None
    return number if number == number and abs(number) != float("inf") else None   # reject NaN / inf


def to_date(value: Any) -> Optional[date]:
    """ISO first, then common day-first Indian formats. Anything else -> None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _clean_text(value: Any, limit: int) -> Optional[str]:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:limit] or None


# ---------------------------------------------------------------------------
# What the LLM returns (lenient)
# ---------------------------------------------------------------------------

class ExtractedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: Optional[str] = None
    amount: Optional[float] = None
    quantity: Optional[float] = None
    category: Optional[str] = None

    @field_validator("amount", "quantity", mode="before")
    @classmethod
    def _number(cls, v):
        return to_number(v)

    @field_validator("description", "category", mode="before")
    @classmethod
    def _text(cls, v):
        return _clean_text(v, 255)


class ExtractedBill(BaseModel):
    model_config = ConfigDict(extra="ignore")

    merchant: Optional[str] = None
    bill_date: Optional[date] = None
    currency: Optional[str] = None
    total: Optional[float] = None
    items: list[ExtractedItem] = Field(default_factory=list)

    @field_validator("total", mode="before")
    @classmethod
    def _number(cls, v):
        return to_number(v)

    @field_validator("bill_date", mode="before")
    @classmethod
    def _date(cls, v):
        return to_date(v)

    @field_validator("merchant", "currency", mode="before")
    @classmethod
    def _text(cls, v):
        return _clean_text(v, 255)

    @field_validator("items", mode="before")
    @classmethod
    def _items(cls, v):
        # The model sometimes returns null or a single object instead of a list.
        if v is None:
            return []
        if isinstance(v, dict):
            return [v]
        return v


# ---------------------------------------------------------------------------
# The cleaned draft shown to the user (strict)
# ---------------------------------------------------------------------------

class BillItem(BaseModel):
    description: str = Field(min_length=1, max_length=255)
    amount: float = Field(gt=0)
    quantity: Optional[float] = None
    category: str = Field(min_length=1, max_length=100)
    # V8: who chose the category. "extractor" = the bill-reading model; "derived" = the added taxes line (it follows
    # the biggest category); otherwise the category model that filled in (llm | finetuned | embed_lr | keyword).
    # needs_review: no confident category, ask the user to check it. Defaults keep drafts stored before V8 readable.
    category_source: str = "extractor"
    needs_review: bool = False


class BillDraft(BaseModel):
    merchant: Optional[str] = None
    bill_date: Optional[date] = None
    currency: str = "INR"
    total: Optional[float] = None
    items: list[BillItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    source: Optional[str] = None                # "pdf_text" | "vision"


# ---------------------------------------------------------------------------
# API shapes
# ---------------------------------------------------------------------------

class ConfirmExpense(BaseModel):
    """One expense row exactly as the user left it on the review screen."""

    amount: float = Field(gt=0, lt=10_000_000_000)
    category: str = Field(min_length=1, max_length=100)
    description: Optional[str] = Field(None, max_length=255)
    expense_date: Optional[date] = None
    # What the model suggested for this row. Used only to record category corrections.
    predicted_category: Optional[str] = Field(None, max_length=100)

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("description", "predicted_category", mode="before")
    @classmethod
    def _optional_text(cls, v):
        if v is None:
            return None
        v = str(v).strip()
        return v or None


class BillConfirm(BaseModel):
    expenses: list[ConfirmExpense] = Field(min_length=1, max_length=100)
    merchant: Optional[str] = Field(None, max_length=255)


class BillOut(BaseModel):
    id: int
    status: str
    original_filename: str
    content_type: str
    page_count: Optional[int] = None
    source: Optional[str] = None
    draft: Optional[BillDraft] = None
    error: Optional[str] = None
    created_at: Optional[datetime] = None
    duplicate: bool = False                     # True when this upload matched an earlier one

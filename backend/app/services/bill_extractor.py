"""Turn a bill into a validated, user-reviewable draft.

Pipeline:  bill text OR page images -> LLM (JSON mode, through the V4 gateway) -> lenient parse
-> one repair attempt if the JSON is unusable -> cleanup and sanity checks -> BillDraft.

Text (a PDF's own text layer) goes to the text model. Photos, scans and handwriting go to a
vision model, which reads the pictures directly (there is no separate OCR step).

Safety rules baked in
  * Model output is never trusted: it is parsed leniently, then cleaned into a strict BillDraft.
  * The bill is UNTRUSTED DATA. Text is fenced in <bill> tags, the system prompt says to ignore
    instructions inside the document, and the call has no tools, so the worst a malicious bill
    can do is produce wrong numbers, which the review screen and sanity checks catch.
  * Nothing is saved here. The user must confirm the draft first.

The prompts live in app/prompts/bill_extract.py (versioned; the bill_extract eval suite measures them).

Categories (V8): the bill model's own category wins. An item it gave none of the 7 for is "Other" with
needs_review; fill_categories() (called by the upload route, after extract_bill) then asks
app/ml/category_model.py from the item's description, and re-points the taxes line to the biggest category.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from pydantic import ValidationError

from app.core.categories import DEFAULT_CATEGORY, is_known_category, normalize_category
from app.llm.gateway import DEFAULT_MODEL, LLMError, chat
from app.llm.json_utils import loads_lenient
from app.ml import category_model
from app.prompts import bill_extract as prompt
from app.schemas.bill import BillDraft, BillItem, ExtractedBill
from app.services.bill_reader import BillContent

logger = logging.getLogger("vaultai.bills")

# Override with BILL_VISION_MODEL to try another Groq vision model without a code change.
DEFAULT_VISION_MODEL = "qwen/qwen3.8-27b"

MAX_TEXT_CHARS = 6000           # about 1.5-2k tokens; keeps us well inside Groq's tokens-per-minute limits
MAX_OUTPUT_TOKENS = 2500        # generous: a reasoning model spends part of this thinking
TEXT_TIMEOUT_S = 45
VISION_TIMEOUT_S = 75           # uploading the pictures and reading handwriting takes longer
NODE = "bill_extract"

DATE_PAST_LIMIT = timedelta(days=400)
DATE_FUTURE_LIMIT = timedelta(days=1)
TOTAL_TOLERANCE_ABS = 1.0       # rupees
TOTAL_TOLERANCE_REL = 0.01      # 1% of the bill total

TAX_LINE_DESCRIPTION = "Taxes and charges"
PLACEHOLDER_ITEM = "Item"         # a line the model gave no description for
PLACEHOLDER_TOTAL = "Bill total"  # the single line when no items and no merchant were found


# Currency printed on a bill. Used only as a backstop for the model (see currency_in_text).
_RUPEE_MARKERS = re.compile(r"₹|\bRs\b|\bINR\b|\brupees?\b", re.IGNORECASE)
_FOREIGN_MARKERS = {
    "USD": re.compile(r"\$|\bUSD\b"),
    "EUR": re.compile(r"€|\bEUR\b"),
    "GBP": re.compile(r"£|\bGBP\b"),
    "AED": re.compile(r"\bAED\b|\bDhs?\b"),
}


def currency_in_text(text: str) -> Optional[str]:
    """The foreign currency a bill's text is clearly in: exactly one foreign symbol/code and no rupee
    marker. None when it is rupees, unclear, or there is no text (photos)."""
    if not text or _RUPEE_MARKERS.search(text):
        return None
    found = [code for code, marker in _FOREIGN_MARKERS.items() if marker.search(text)]
    return found[0] if len(found) == 1 else None


class ExtractionFailed(Exception):
    """The bill could not be turned into a draft. str(exc) is safe to show to the user."""


# ---------------------------------------------------------------------------
# LLM call and parsing
# ---------------------------------------------------------------------------

def _parse(raw: str) -> tuple[Optional[ExtractedBill], str]:
    """(bill, "") on success, (None, reason) when the reply is unusable."""
    data, problem = loads_lenient(raw)
    if data is None:
        return None, problem
    if not isinstance(data, dict):
        return None, "the top level must be a JSON object"
    try:
        return ExtractedBill.model_validate(data), ""
    except ValidationError as exc:
        return None, f"wrong shape: {str(exc)[:300]}"


async def _ask(messages: list[dict], *, vision: bool) -> str:
    if vision:
        model = os.getenv("BILL_VISION_MODEL") or DEFAULT_VISION_MODEL
        effort = os.getenv("BILL_VISION_REASONING_EFFORT") or None      # not sent unless set: model-specific
        timeout = VISION_TIMEOUT_S
    else:
        model = os.getenv("BILL_EXTRACT_MODEL") or DEFAULT_MODEL
        effort = None                                                    # the gateway picks one for gpt-oss
        timeout = TEXT_TIMEOUT_S
    try:
        result = await chat(
            messages,
            model=model,
            temperature=0.0,
            max_tokens=MAX_OUTPUT_TOKENS,
            json_mode=True,
            reasoning_effort=effort,
            timeout_s=timeout,
            node=NODE,
            prompt_version=prompt.VERSION,
        )
    except LLMError as exc:                             # includes config, timeout, HTTP, empty reply
        logger.warning("bill extraction LLM call failed: %s", exc)
        raise ExtractionFailed(
            "The AI service could not analyse this bill right now. Please try again in a minute."
        ) from exc
    return result.text


def _build_messages(content: BillContent, today: date) -> list[dict]:
    if content.images:
        pictures = [{"type": "image_url", "image_url": {"url": url}} for url in content.images]
        return [
            {"role": "system", "content": prompt.system(today, vision=True)},
            {"role": "user", "content": [{"type": "text", "text": prompt.VISION_USER_TEXT}, *pictures]},
        ]
    return [
        {"role": "system", "content": prompt.system(today)},
        {"role": "user", "content": prompt.user_text(content.text[:MAX_TEXT_CHARS])},
    ]


def _repair_messages(messages: list[dict], raw: str, problem: str, *, vision: bool) -> list[dict]:
    clipped = raw[:MAX_OUTPUT_TOKENS * 4]
    if vision:
        # Do not send the pictures a second time: it would double the tokens. Ask for the reply to be fixed.
        return [
            messages[0],
            {"role": "user", "content": prompt.repair_after_vision(problem, clipped)},
        ]
    return messages + [
        {"role": "assistant", "content": clipped},
        {"role": "user", "content": prompt.repair(problem)},
    ]


async def extract_bill(content: BillContent, today: Optional[date] = None) -> BillDraft:
    """Extract a BillDraft from a bill's text or page images. Raises ExtractionFailed with a user-safe message."""
    today = today or date.today()
    vision = bool(content.images)
    messages = _build_messages(content, today)

    raw = await _ask(messages, vision=vision)
    bill, problem = _parse(raw)

    if bill is None:                                    # one repair attempt, then give up
        logger.info("bill extraction reply unusable (%s); asking the model to repair it", problem)
        bill, problem = _parse(await _ask(_repair_messages(messages, raw, problem, vision=vision), vision=vision))
        if bill is None:
            raise ExtractionFailed(
                "The bill's details could not be read reliably. Try a clearer file, or add the expense manually."
            )

    # Backstop: a bill printed in dollars must never be saved as rupees because the model left the
    # currency out (eval b022). Only when the text is unambiguous; the model's other answers stand.
    printed = currency_in_text(content.text)
    if printed and (bill.currency is None or bill.currency.strip().upper() == "INR"):
        logger.info("bill currency set to %s from the bill text (model said %r)", printed, bill.currency)
        bill = bill.model_copy(update={"currency": printed})

    return build_draft(bill, today, source=content.source)


# ---------------------------------------------------------------------------
# Cleanup and sanity checks
# ---------------------------------------------------------------------------

def build_draft(extracted: ExtractedBill, today: date, *, source: Optional[str] = None) -> BillDraft:
    """Clean the model's output into a strict draft, and list everything the user should double-check."""
    warnings: list[str] = []

    # --- items ---------------------------------------------------------------
    items: list[BillItem] = []
    ignored = 0
    for raw in extracted.items:
        if raw.amount is None or raw.amount <= 0:
            ignored += 1
            continue
        known = is_known_category(raw.category)
        items.append(BillItem(
            description=raw.description or PLACEHOLDER_ITEM,
            amount=round(raw.amount, 2),
            quantity=raw.quantity if raw.quantity and raw.quantity > 0 else None,
            category=normalize_category(raw.category) if known else DEFAULT_CATEGORY,
            needs_review=not known,
        ))
    if ignored:
        warnings.append(f"{ignored} line(s) with no amount, zero or negative amounts (such as discounts) were ignored.")

    # --- total ---------------------------------------------------------------
    total = round(extracted.total, 2) if extracted.total and extracted.total > 0 else None
    items_sum = round(sum(item.amount for item in items), 2)

    if total is None and items:
        total = items_sum
    elif total is not None and items:
        gap = round(total - items_sum, 2)
        tolerance = max(TOTAL_TOLERANCE_ABS, TOTAL_TOLERANCE_REL * total)
        if gap > tolerance:
            # What was actually paid is the bill total. Show the difference explicitly (usually GST or
            # service charge) instead of silently recording less than the user spent.
            items.append(BillItem(
                description=TAX_LINE_DESCRIPTION,
                amount=gap,
                category=_dominant_category(items),
                category_source="derived",
            ))
            warnings.append(
                f"Items add up to {items_sum:g} but the bill total is {total:g}. "
                f"A '{TAX_LINE_DESCRIPTION}' line of {gap:g} was added to match. Delete it if it is wrong."
            )
        elif gap < -tolerance:
            warnings.append(
                f"Items add up to {items_sum:g}, which is more than the bill total of {total:g}. "
                "A discount may apply. Check the amounts."
            )

    if not items and total:
        items.append(BillItem(
            description=extracted.merchant or PLACEHOLDER_TOTAL,
            amount=total,
            category=DEFAULT_CATEGORY,
            needs_review=True,                  # fill_categories() can suggest one from the merchant name
        ))
        warnings.append("No individual lines were found, so the bill total is shown as a single expense.")
    elif not items:
        warnings.append("No amounts were found on this bill. Add the expense manually, or try a clearer file.")

    # --- date and currency ---------------------------------------------------
    bill_date = extracted.bill_date
    if bill_date is None:
        warnings.append("No bill date was found. Today's date is used unless you change it.")
    elif bill_date < today - DATE_PAST_LIMIT or bill_date > today + DATE_FUTURE_LIMIT:
        warnings.append(f"The bill date ({bill_date.isoformat()}) looks unusual. Check it.")

    currency = (extracted.currency or "INR").strip().upper()[:3] or "INR"
    if currency != "INR":
        warnings.append(f"The bill is in {currency}. Amounts were not converted to rupees.")

    return BillDraft(
        merchant=extracted.merchant,
        bill_date=bill_date,
        currency=currency,
        total=total,
        items=items,
        warnings=warnings,
        source=source,
    )


async def fill_categories(draft: BillDraft) -> BillDraft:
    """Items the bill model gave no usable category get one from the category model (all at once), and the taxes
    line follows the new biggest category. Items with only a placeholder description are left as "Other" to check.
    category_model.suggest always answers (its last resort is the keyword map)."""
    todo = [i for i, item in enumerate(draft.items)
            if item.category_source == "extractor" and item.needs_review
            and item.description not in (PLACEHOLDER_ITEM, PLACEHOLDER_TOTAL)]
    if not todo:
        return draft
    suggestions = await asyncio.gather(*(category_model.suggest(draft.items[i].description) for i in todo))
    items = list(draft.items)
    for i, suggestion in zip(todo, suggestions):
        items[i] = items[i].model_copy(update={"category": suggestion.category, "category_source": suggestion.source,
                                               "needs_review": suggestion.needs_review})
    priced = [item for item in items if item.category_source != "derived"]
    items = [item.model_copy(update={"category": _dominant_category(priced)}) if item.category_source == "derived"
             else item for item in items]
    logger.info("bill categories: %d of %d item(s) filled in by the category model", len(todo), len(items))
    return draft.model_copy(update={"items": items})


def _dominant_category(items: list[BillItem]) -> str:
    """The category with the largest summed amount: where an unlisted tax/charge most likely belongs."""
    totals: dict[str, float] = defaultdict(float)
    for item in items:
        totals[item.category] += item.amount
    return max(totals, key=totals.get) if totals else DEFAULT_CATEGORY

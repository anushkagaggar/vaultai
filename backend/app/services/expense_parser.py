"""Turn a typed or spoken sentence into expense drafts (V6).

    "spent 450 on groceries yesterday"  ->  [ExpenseDraft(amount=450, category="Food", description="groceries", expense_date=<yesterday>)]

The LLM only reads the sentence. Everything it says is checked in code: the amount must be a sane
positive number, the category one of core/categories.py, and relative dates ("yesterday", "2 days
ago") are turned into calendar dates here, not by the model, so they cannot be off by a day because
the model guessed today's date. Nothing is saved: the chat shows a confirm card first.

Category (V8): the parse model's own choice wins, since it read the whole sentence. Only when it gives none of
the 7 does app/ml/category_model.py suggest one from the description (no extra model call in the usual case).
A draft with neither is "Other" with needs_review set.

The prompt itself lives in app/prompts/expense_parse.py (versioned; the eval suite measures it).
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, timedelta
from typing import Any, Optional

from app.core.categories import DEFAULT_CATEGORY, is_known_category, normalize_category
from app.llm.gateway import DEFAULT_MODEL, LLMError, chat
from app.llm.json_utils import loads_lenient
from app.ml import category_model
from app.prompts import expense_parse as prompt
from app.schemas.bill import to_number
from app.schemas.expense import ExpenseDraft

logger = logging.getLogger("vaultai.expense_parser")

NODE = "expense_parse"
MAX_TEXT_CHARS = 500
MAX_DRAFTS = 10
MAX_OUTPUT_TOKENS = 1200        # generous: a reasoning model spends part of this thinking
TIMEOUT_S = 25
MAX_AMOUNT = 10_000_000.0       # one crore: anything above is almost certainly a misheard number
DATE_PAST_LIMIT = timedelta(days=400)
MAX_DESCRIPTION_CHARS = 255


class ParseFailed(Exception):
    """The sentence could not be analysed. str(exc) is safe to show to the user."""


def _days_ago(value: Any) -> Optional[int]:
    number = to_number(value)
    if number is None or number != int(number):
        return None
    return int(number)


def _weekday_offset(name: Any, today: date) -> Optional[int]:
    """Days back to the most recent `name` day before today ("last saturday" said on a Saturday = 7)."""
    if not isinstance(name, str):
        return None
    key = name.strip().lower()[:3]
    matches = [i for i, day in enumerate(prompt.WEEKDAYS) if day.startswith(key)] if len(key) == 3 else []
    if len(matches) != 1:
        return None
    return (today.weekday() - matches[0]) % 7 or 7


def resolve_date(explicit: Any, days_ago: Any, today: date, weekday: Any = None) -> date:
    """Calendar date for one draft. A stated date wins, then a named weekday, then 'N days ago', else
    today. Never in the future."""
    if isinstance(explicit, str):
        try:
            stated = date.fromisoformat(explicit.strip()[:10])
        except ValueError:
            stated = None
        if stated is not None:
            if stated > today:                               # "25 December" said in March means last December
                try:
                    stated = stated.replace(year=stated.year - 1)
                except ValueError:                           # 29 February
                    stated = None
            if stated is not None and today - DATE_PAST_LIMIT <= stated <= today:
                return stated
    offset = _weekday_offset(weekday, today)
    if offset is None:
        offset = _days_ago(days_ago)
    if offset is not None and 0 <= offset <= DATE_PAST_LIMIT.days:
        return today - timedelta(days=offset)
    return today


def _clean_item(item: Any, today: date) -> Optional[ExpenseDraft]:
    if not isinstance(item, dict):
        return None
    amount = to_number(item.get("amount"))
    if amount is None or amount <= 0 or amount > MAX_AMOUNT:
        return None
    description = item.get("description")
    description = " ".join(description.split())[:MAX_DESCRIPTION_CHARS] if isinstance(description, str) else None
    category = item.get("category")
    known = isinstance(category, str) and is_known_category(category)
    return ExpenseDraft(
        amount=round(amount, 2),
        category=normalize_category(category) if known else DEFAULT_CATEGORY,
        description=description or None,
        expense_date=resolve_date(item.get("date"), item.get("days_ago"), today, item.get("weekday")),
        needs_review=not known,              # fill_categories() replaces this guess when there is a description
    )


async def _suggested(draft: ExpenseDraft) -> ExpenseDraft:
    suggestion = await category_model.suggest(draft.description)
    return draft.model_copy(update={"category": suggestion.category, "category_source": suggestion.source,
                                    "needs_review": suggestion.needs_review})


async def fill_categories(drafts: list[ExpenseDraft]) -> list[ExpenseDraft]:
    """Drafts whose category the parser left out (or gave outside the 7) get one from the category model,
    all at once. category_model.suggest always answers (its last resort is the keyword map)."""
    todo = [i for i, d in enumerate(drafts) if d.category_source == "parser" and d.needs_review and d.description]
    if not todo:
        return drafts
    filled = await asyncio.gather(*(_suggested(drafts[i]) for i in todo))
    drafts = list(drafts)
    for i, draft in zip(todo, filled):
        drafts[i] = draft
    return drafts


async def parse_expenses(text: str, today: Optional[date] = None) -> list[ExpenseDraft]:
    """Drafts found in `text` (possibly none). Raises ParseFailed if the AI service could not be used."""
    today = today or date.today()
    text = prompt.clean_message(text)[:MAX_TEXT_CHARS]
    if not text:
        return []

    messages = [
        {"role": "system", "content": prompt.system(today)},
        {"role": "user", "content": prompt.user(text)},
    ]
    try:
        result = await chat(
            messages,
            model=os.getenv("EXPENSE_PARSE_MODEL") or DEFAULT_MODEL,
            temperature=0.0,
            max_tokens=MAX_OUTPUT_TOKENS,
            json_mode=True,
            timeout_s=TIMEOUT_S,
            node=NODE,
            prompt_version=prompt.VERSION,
        )
    except LLMError as exc:                                  # config, timeout, HTTP, empty reply
        logger.warning("expense parse LLM call failed: %s", exc)
        raise ParseFailed("The AI service could not read that message right now.") from exc

    data, problem = loads_lenient(result.text)
    items = data.get("expenses") if isinstance(data, dict) else None
    if not isinstance(items, list):
        logger.warning("expense parse reply unusable: %s", problem or "no 'expenses' list")
        raise ParseFailed("The AI service sent a reply I could not read.")

    drafts = [d for d in (_clean_item(i, today) for i in items[:MAX_DRAFTS]) if d is not None]
    drafts = await fill_categories(drafts)
    logger.info("expense parse: %d item(s) in, %d draft(s) out, %d category filled in", len(items), len(drafts),
                sum(d.category_source != "parser" for d in drafts))
    return drafts

"""V8 rung 1: the keyword map, the baseline every other rung must beat.

A copy of CATEGORY_KEYWORDS in vaultai-frontend/lib/expenseIntent.ts (the offline fallback parser), with the same
matching: the first keyword, in this order, found ANYWHERE in the lower-cased text wins; nothing found -> Other.
It is copied as-is, flaws included ("ola" is found in "chocolate", "eat" in "theatre"), because the point is to
measure what the app does today. tests/test_category_rules.py fails if the two copies drift apart.
"""
from __future__ import annotations

from app.core.categories import DEFAULT_CATEGORY

VERSION = "keywords.v1"

KEYWORDS: dict[str, str] = {
    "food": "Food", "grocery": "Food", "groceries": "Food", "restaurant": "Food", "eat": "Food", "lunch": "Food",
    "dinner": "Food", "breakfast": "Food",
    "transport": "Transport", "cab": "Transport", "uber": "Transport", "ola": "Transport", "auto": "Transport",
    "bus": "Transport", "train": "Transport", "fuel": "Transport", "petrol": "Transport",
    "shopping": "Shopping", "clothes": "Shopping", "clothing": "Shopping", "amazon": "Shopping", "flipkart": "Shopping",
    "utilities": "Utilities", "electricity": "Utilities", "water": "Utilities", "internet": "Utilities",
    "wifi": "Utilities", "mobile": "Utilities", "recharge": "Utilities",
    "health": "Health", "medicine": "Health", "doctor": "Health", "hospital": "Health", "pharmacy": "Health",
    "gym": "Health",
    "entertainment": "Entertainment", "movie": "Entertainment", "netflix": "Entertainment", "game": "Entertainment",
}


def classify(text: str) -> tuple[str, str | None]:
    """(category, the keyword that decided it or None)."""
    lower = text.lower()
    for keyword, category in KEYWORDS.items():
        if keyword in lower:
            return category, keyword
    return DEFAULT_CATEGORY, None

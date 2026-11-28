"""
Single source of truth for expense categories.

The dashboard dropdown (vaultai-frontend/lib/categories.ts) mirrors this list.
Keep both in sync when you add or rename a category.

Notes
-----
- The API stores categories lower-cased (see routes/expenses.py create_expense),
  and analytics / the budget optimiser group by that lower-cased string.
  Use `category_key()` when you need the stored form.
- Users may already have free-text categories in the database. These helpers are
  meant for *model output* (LLM extraction, a future classifier), not for
  rejecting what a user typed.
"""

from __future__ import annotations

CATEGORIES: list[str] = [
    "Food",
    "Transport",
    "Shopping",
    "Utilities",
    "Health",
    "Entertainment",
    "Other",
]

DEFAULT_CATEGORY = "Other"

_BY_KEY: dict[str, str] = {c.lower(): c for c in CATEGORIES}


def category_key(name: str) -> str:
    """Stored / grouping form of a category: stripped and lower-cased."""
    return name.strip().lower()


def is_known_category(value: str | None) -> bool:
    """True if `value` is one of CATEGORIES (case-insensitive)."""
    return bool(value) and category_key(value) in _BY_KEY


def normalize_category(value: str | None, default: str = DEFAULT_CATEGORY) -> str:
    """
    Map free text to a canonical display category.

    Returns the canonical name (e.g. "Food") when `value` matches one of CATEGORIES
    case-insensitively, otherwise `default`.
    """
    if not value:
        return default
    return _BY_KEY.get(category_key(value), default)

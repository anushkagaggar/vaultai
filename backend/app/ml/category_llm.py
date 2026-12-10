"""V8 rung 2: ask the LLM (few-shot prompt, app/prompts/category.py) for one category.

The app's primary category model (through app/ml/category_model.py); evals/suites/category_llm.py measures it.
A reply that is not one of CATEGORIES is returned as Other with valid=False, so the eval can count how often the
model breaks the format (and category_model falls back to the next model).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from app.core.categories import DEFAULT_CATEGORY, is_known_category, normalize_category
from app.llm.gateway import DEFAULT_MODEL, chat
from app.llm.json_utils import loads_lenient
from app.prompts import category as prompt

NODE = "category_llm"
MAX_OUTPUT_TOKENS = 600         # a reasoning model spends part of this thinking
TIMEOUT_S = 20


@dataclass
class LLMCategory:
    category: str
    valid: bool                 # the reply was a known category
    raw: str


def model_name() -> str:
    return os.getenv("CATEGORY_LLM_MODEL") or DEFAULT_MODEL


async def classify(text: str) -> LLMCategory:
    """Raises app.llm.gateway.LLMError when the call fails (the eval counts that as an error row)."""
    result = await chat(
        [{"role": "system", "content": prompt.system()}, {"role": "user", "content": prompt.user(text)}],
        model=model_name(),
        temperature=0.0,
        max_tokens=MAX_OUTPUT_TOKENS,
        json_mode=True,
        timeout_s=TIMEOUT_S,
        node=NODE,
        prompt_version=prompt.VERSION,
    )
    data, _ = loads_lenient(result.text)
    value = data.get("category") if isinstance(data, dict) else None
    if isinstance(value, str) and is_known_category(value):
        return LLMCategory(normalize_category(value), True, result.text)
    return LLMCategory(DEFAULT_CATEGORY, False, result.text)

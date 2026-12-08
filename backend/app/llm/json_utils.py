"""Lenient JSON reading for LLM replies (shared by the bill extractor and the expense parser).

A model asked for "ONE JSON object" still sometimes wraps it in a code fence, prints its
<think>...</think> notes first, or adds a sentence around it. Treat the reply as untrusted text and
pull the object out; the caller then validates the shape.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_THINKING = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)    # some reasoning models print their notes


def loads_lenient(raw: str) -> tuple[Optional[Any], str]:
    """(parsed value, "") on success, (None, reason) when no JSON can be found in the reply."""
    text = _FENCE.sub("", _THINKING.sub("", raw).strip()).strip()
    try:
        return json.loads(text), ""
    except ValueError as exc:
        first, last = text.find("{"), text.rfind("}")           # chatter around the object: keep just the object
        try:
            data = json.loads(text[first:last + 1]) if 0 <= first < last else None
        except ValueError:
            data = None
        if data is None:
            return None, f"not valid JSON ({exc})"
        return data, ""

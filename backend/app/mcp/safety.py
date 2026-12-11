"""Making tool output safe to hand to an AI client.

Tool results can carry text the user typed (expense descriptions, merchants, plan explanations). To
the client's model that text is data, never instructions, and it must not be able to hide anything:
  * control characters (except newline and tab) and Unicode direction overrides are removed;
  * the whole result is capped at MAX_OUTPUT_CHARS; a bigger result is refused with a hint to narrow
    the question, rather than cut mid-way, so the model never reads half a list as the full answer.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

MAX_OUTPUT_CHARS = 16_000

# C0 controls except \t \n, DEL, C1 controls, and bidi embeddings/overrides/isolates.
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]")


class OutputTooLarge(Exception):
    pass


def clean(value: Any) -> Any:
    """The same structure with every string stripped of unsafe characters."""
    if isinstance(value, str):
        return _UNSAFE.sub("", value)
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def render(result: Any) -> str:
    """Cleaned JSON text for the client. Raises OutputTooLarge past MAX_OUTPUT_CHARS."""
    text = json.dumps(clean(result), ensure_ascii=False, default=str, separators=(",", ":"))
    if len(text) > MAX_OUTPUT_CHARS:
        raise OutputTooLarge(
            f"The answer is too large ({len(text)} characters). Ask for a shorter period or a smaller limit."
        )
    return text


def args_hash(args: dict) -> str:
    """What the audit log keeps instead of the arguments (which can contain text the user typed)."""
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode("utf-8")).hexdigest()

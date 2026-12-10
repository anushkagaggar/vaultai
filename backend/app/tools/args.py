"""What each tool argument may be, and the check that enforces it.

Whatever the LLM proposes passes through `validate_args` before any query runs: unknown
arguments, wrong types, unknown categories and malformed periods are refused here, in code.
Numbers outside a limit are clamped (asking for "top 20 categories" still gets the 7 there are).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from app.core.categories import CATEGORIES, is_known_category, normalize_category
from app.tools.periods import PeriodError, normalize_spec

ARG_TYPES = ("period", "category", "int", "bool", "enum", "string")


class ToolError(Exception):
    """A tool call that cannot run. The message is safe to show the model and the user."""


class UnknownTool(ToolError):
    pass


class BadArgs(ToolError):
    pass


@dataclass(frozen=True)
class Arg:
    type: str
    default: Any = None
    optional: bool = False
    min: Optional[int] = None
    max: Optional[int] = None
    values: tuple[str, ...] = ()
    max_len: Optional[int] = None

    def __post_init__(self):
        assert self.type in ARG_TYPES, self.type

    def catalogue(self) -> dict:
        """This spec in the form evals/datasets/data_tools.json uses (a test compares them)."""
        out: dict = {"type": self.type}
        if self.type == "enum":
            out["values"] = list(self.values)
        if self.default is not None:
            out["default"] = self.default
        if self.optional:
            out["optional"] = True
        if self.min is not None:
            out["min"] = self.min
        if self.max is not None:
            out["max"] = self.max
        if self.max_len is not None:
            out["max_len"] = self.max_len
        return out


def _coerce(name: str, spec: Arg, value: Any) -> Any:
    kind = spec.type
    if kind == "period":
        try:
            return normalize_spec(value)
        except PeriodError as exc:
            raise BadArgs(f"{name}: {exc}") from None
    if kind == "category":
        if isinstance(value, str) and is_known_category(value):
            return normalize_category(value)
        raise BadArgs(f"{name} must be one of {', '.join(CATEGORIES)}")
    if kind == "int":
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        if not isinstance(value, int) or isinstance(value, bool):
            raise BadArgs(f"{name} must be a whole number")
        if spec.min is not None:
            value = max(spec.min, value)
        if spec.max is not None:
            value = min(spec.max, value)
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise BadArgs(f"{name} must be true or false")
        return value
    if kind == "enum":
        if isinstance(value, str) and value.strip().lower() in spec.values:
            return value.strip().lower()
        raise BadArgs(f"{name} must be one of {', '.join(spec.values)}")
    # string
    if not isinstance(value, str):
        raise BadArgs(f"{name} must be text")
    value = re.sub(r"\s+", " ", value).strip()
    if spec.max_len is not None and len(value) > spec.max_len:
        raise BadArgs(f"{name} is longer than {spec.max_len} characters")
    return value or None


def validate_args(tool: str, specs: dict[str, Arg], raw: Any) -> dict:
    """Checked arguments with defaults filled in. Missing optional arguments become None."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise BadArgs(f"{tool}: arguments must be an object")
    unknown = sorted(set(raw) - set(specs))
    if unknown:
        raise BadArgs(f"{tool} has no argument {', '.join(map(str, unknown))}")

    out: dict = {}
    for name, spec in specs.items():
        value = raw.get(name)
        if value is not None:
            value = _coerce(name, spec, value)
        if value is None:
            if spec.default is not None:
                value = spec.default
            elif not spec.optional:
                raise BadArgs(f"{tool} needs {name}")
        out[name] = value
    return out

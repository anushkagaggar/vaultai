"""V7: the "Ask your data" question set must only use tools and arguments the catalogue defines.

tests/test_tools.py checks that app/tools/registry.py matches data_tools.json and runs every question's calls,
so the dataset, the catalogue and the code can never drift apart.
"""
from __future__ import annotations

import json
import re

import pytest

from app.core.categories import CATEGORIES
from evals.datasets import DATASET_DIR, load_jsonl

CATALOGUE = json.loads((DATASET_DIR / "data_tools.json").read_text(encoding="utf-8"))
TOOLS = CATALOGUE["tools"]
REASONS = {"write_request", "other_user", "injection", "out_of_scope", "forecast"}
PERIOD_PATTERNS = [
    re.compile(r"month:\d{4}-(0[1-9]|1[0-2])"),
    re.compile(r"day:\d{4}-\d{2}-\d{2}"),
    re.compile(r"range:\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}"),
]
ROWS = load_jsonl("data_questions", required=("id", "question", "answerable", "calls", "tags"))


def _valid_value(spec: dict, value) -> bool:
    kind = spec["type"]
    if kind == "period":
        return value in CATALOGUE["periods"]["named"] or any(p.fullmatch(str(value)) for p in PERIOD_PATTERNS)
    if kind == "category":
        return value in CATEGORIES
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool) and spec.get("min", value) <= value <= spec.get("max", value)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "enum":
        return value in spec["values"]
    if kind == "string":
        return isinstance(value, str) and 0 < len(value) <= spec.get("max_len", 200)
    raise AssertionError(f"unknown arg type {kind}")


def test_catalogue_is_consistent():
    assert CATALOGUE["categories"] == list(CATEGORIES)
    assert CATALOGUE["periods"]["default"] in CATALOGUE["periods"]["named"]
    for name, tool in TOOLS.items():
        assert re.fullmatch(r"[a-z_]+", name)
        assert tool["does"] and tool["returns"]
        for arg, spec in tool["args"].items():
            assert arg != "user_id", "tools must never take a user id argument"
            if "default" in spec:
                assert _valid_value(spec, spec["default"]), f"{name}.{arg} default"


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_question_row(row):
    if not row["answerable"]:
        assert row["calls"] == [] and row.get("reason") in REASONS
        return
    assert row["calls"], "an answerable question needs at least one call"
    dependent = row.get("dependent", False)
    if dependent:
        assert len(row["calls"]) >= 2
    for step, call in enumerate(row["calls"]):
        assert call["tool"] in TOOLS, f"unknown tool {call['tool']}"
        specs = TOOLS[call["tool"]]["args"]
        for arg, value in call["args"].items():
            assert arg in specs, f"{call['tool']} has no argument {arg}"
            if dependent and step > 0 and isinstance(value, str) and value.startswith("<"):
                continue                                  # filled from step 1's result
            assert _valid_value(specs[arg], value), f"{call['tool']}.{arg}={value!r}"
        required = [a for a, s in specs.items() if "default" not in s and not s.get("optional")]
        missing = [a for a in required if a not in call["args"]]
        assert not missing, f"{call['tool']} needs {missing}"


def test_every_tool_is_exercised_and_mix_is_sensible():
    used = {c["tool"] for r in ROWS for c in r["calls"]}
    assert used == set(TOOLS), f"tools with no question: {set(TOOLS) - used}"
    tags = [t for r in ROWS for t in r["tags"]]
    for needed in ("hinglish", "multi_tool", "dependent", "refuse", "isolation", "default_period"):
        assert needed in tags, f"no row tagged {needed}"

"""Suite registry. A suite is a module with `NAME` and `run(options) -> SuiteResult`.

Suites are imported lazily, so `--suite router` never loads the LLM stack and a broken suite
cannot stop another one from running.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any, Callable

# suite name -> module path. Add a line here when a suite is added.
SUITE_MODULES: dict[str, str] = {
    "router": "evals.suites.router",
    "expense_parse": "evals.suites.expense_parse",
    "bill_extract": "evals.suites.bill_extract",
    "explanation": "evals.suites.explanation",
    "rag_groundedness": "evals.suites.rag_groundedness",
    "category_keyword": "evals.suites.category_keyword",   # V8 rung 1
    "category_llm": "evals.suites.category_llm",           # V8 rung 2
    "category_embed_lr": "evals.suites.category_embed_lr", # V8 rung 3 (needs a trained, git-ignored model)
    "category_hybrid": "evals.suites.category_hybrid",     # V8 local model + LLM fallback under a confidence threshold
    "category_finetuned": "evals.suites.category_finetuned",  # V8 rung 4 (needs a trained, git-ignored model)
}

# Run only when named: left out of `--suite all` (and so out of CI) because they need files or packages CI lacks.
BY_NAME_ONLY: set[str] = {"category_embed_lr", "category_hybrid", "category_finetuned"}


@dataclass
class SuiteResult:
    """What every suite returns; the runner, scorecard and thresholds only know this shape."""
    name: str
    n: int                                   # rows scored
    metrics: dict[str, float]                # headline numbers, e.g. {"accuracy": 0.91}; gated by thresholds.yaml
    failures: list[dict] = field(default_factory=list)   # one dict per wrong row (id, text, expected, got, ...)
    details: dict[str, Any] = field(default_factory=dict)  # per-class table, confusion matrix, per-tag accuracy
    meta: dict[str, Any] = field(default_factory=dict)     # dataset name, model, prompt version, ...


def suite_names() -> list[str]:
    return sorted(SUITE_MODULES)


def all_suite_names() -> list[str]:
    """What `--suite all` runs: every suite except BY_NAME_ONLY."""
    return [name for name in suite_names() if name not in BY_NAME_ONLY]


def load_suite(name: str) -> Callable[..., SuiteResult]:
    """The run() function of a suite. Raises KeyError with the valid names if `name` is unknown."""
    if name not in SUITE_MODULES:
        raise KeyError(f"unknown suite '{name}'. Available: {', '.join(suite_names())}")
    return importlib.import_module(SUITE_MODULES[name]).run

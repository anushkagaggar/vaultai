"""category_keyword suite: V8 rung 1, the keyword map (app/ml/category_rules.py, a copy of the frontend's map).
Deterministic. See category_common.py for the dataset, label guide and metrics."""
from __future__ import annotations

from app.ml import category_rules

from evals.suites import SuiteResult
from evals.suites.category_common import run_simple

NAME = "category_keyword"


def _classify(text: str) -> tuple[str, dict]:
    category, keyword = category_rules.classify(text)
    return category, {"matched_keyword": keyword}


def run(options=None) -> SuiteResult:
    return run_simple(NAME, _classify, {"deterministic": True, "method": category_rules.VERSION})

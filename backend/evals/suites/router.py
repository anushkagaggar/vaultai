"""Router suite: how often does the rule-based intent classifier pick the right plan type?

Deterministic: classify_intent() is a pure function, so this suite needs no model, no network and no
recordings, and the same input always gives the same score.

Labels say what a sensible person would want ("expected"), NOT what the router happens to return
today. A wrong row is therefore a finding: either the router has a gap (for example no Hindi
keywords) or the label deserves a second look. The router stays rule-based by design; if a finding
is worth fixing, the fix is a keyword or ordering change, never a model.

Row format (datasets/router.jsonl):
  id, text, expected (budget|invest|goal|simulate|combined|unknown), tags[],
  params (optional, default {}), expected_source (optional: keyword_match|request_params|fallback)
"""
from __future__ import annotations

from app.agents.router_node import classify_intent
from app.agents.State import PlanType

from evals import metrics
from evals.datasets import load_jsonl
from evals.suites import SuiteResult

NAME = "router"
DATASET = "router"
LABELS = [p.value for p in PlanType]            # budget, invest, goal, simulate, combined, unknown
SOURCES = {"keyword_match", "fuzzy_match", "request_params", "fallback"}


def run(options=None) -> SuiteResult:
    rows = load_jsonl(DATASET, required=("id", "text", "expected"), allowed_labels={"expected": set(LABELS)})

    y_true: list[str] = []
    y_pred: list[str] = []
    tagged: list[tuple[list[str], bool]] = []
    failures: list[dict] = []

    for row in rows:
        expected_source = row.get("expected_source")
        if expected_source is not None and expected_source not in SOURCES:
            raise ValueError(f"{row['id']}: bad expected_source {expected_source!r}")

        result = classify_intent(row["text"], row.get("params") or {})
        got = result.plan_type.value
        source_ok = expected_source is None or result.source == expected_source
        ok = got == row["expected"] and source_ok

        y_true.append(row["expected"])
        y_pred.append(got)
        tagged.append((row.get("tags", []), ok))
        if not ok:
            failures.append({
                "id": row["id"],
                "text": row["text"],
                "params": row.get("params") or {},
                "expected": row["expected"],
                "got": got,
                "expected_source": expected_source,
                "got_source": result.source,
                "matched_keyword": result.matched_keyword,
                "tags": row.get("tags", []),
            })

    table = metrics.per_class(y_true, y_pred, LABELS)
    return SuiteResult(
        name=NAME,
        n=len(rows),
        metrics={
            "accuracy": metrics.accuracy(ok for _, ok in tagged),
            "macro_f1": metrics.macro_f1(table),
        },
        failures=failures,
        details={
            "per_class": table,
            "confusion": metrics.confusion(y_true, y_pred, LABELS),
            "by_tag": metrics.accuracy_by_tag(tagged),
        },
        meta={"dataset": f"{DATASET}.jsonl", "deterministic": True},
    )

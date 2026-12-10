"""Shared by every V8 category suite (one suite per rung of the ladder, same dataset, same scoring), so the
numbers in the V8 results table are comparable.

Dataset: datasets/category.jsonl. Row: id, text, expected (one of CATEGORIES), tags[]. Synthetic only; real
descriptions belong in evals/private/.

Label guide (what decides a disputed row):
  Food           groceries, milk, restaurants, cafes, snacks, tiffin/mess, food delivery
  Transport      cabs, autos, fuel, trains, buses, metro, flights, parking, tolls, FASTag, vehicle service/wash
  Shopping       clothes, shoes, accessories, electronics, home/kitchen items, cosmetics, gifts that are things
  Utilities      electricity, water, cooking gas/LPG, internet, mobile/landline, DTH/cable
  Health         doctor, hospital, medicines, tests/scans, dental/eye, therapy, gym/fitness, health insurance, supplements
  Entertainment  movies, streaming, concerts, shows, games, parks, sports tickets, e-book/music subscriptions
  Other          rent, fees/education, donations, salon, house help, laundry, life insurance, loans, bank, tax, pets,
                 cash, money given as a gift, society maintenance
Rows tagged "ambiguous" are the ones where a reasonable person could pick another category; review them first.

Metrics: accuracy, macro_f1 (all 7 classes), min_class_f1 (the weakest category: the V8 plan's "slowest class").
"""
from __future__ import annotations

from typing import Callable, Optional

from app.core.categories import CATEGORIES

from evals import metrics
from evals.datasets import load_jsonl
from evals.suites import SuiteResult

DATASET = "category"

# The label guide above as data: training/category/generate_synthetic.py writes training rows from it, so the training
# labels and the test labels follow the same rules. Change both together.
LABEL_GUIDE: dict[str, str] = {
    "Food": "groceries, milk, restaurants, cafes, snacks, tiffin/mess, food delivery",
    "Transport": "cabs, autos, fuel, trains, buses, metro, flights, parking, tolls, FASTag, vehicle service/wash",
    "Shopping": "clothes, shoes, accessories, electronics, home/kitchen items, cosmetics, gifts that are things",
    "Utilities": "electricity, water, cooking gas/LPG, internet, mobile/landline, DTH/cable",
    "Health": "doctor, hospital, medicines, tests/scans, dental/eye, therapy, gym/fitness, health insurance, supplements",
    "Entertainment": "movies, streaming, concerts, shows, games, parks, sports tickets, e-book/music subscriptions",
    "Other": "rent, fees/education, donations, salon, house help, laundry, life insurance, loans, bank, tax, pets, "
             "cash, money given as a gift, society maintenance",
}


def load_rows() -> list[dict]:
    return load_jsonl(DATASET, required=("id", "text", "expected"), allowed_labels={"expected": set(CATEGORIES)})


def score(name: str, rows: list[dict], predictions: list[tuple[Optional[str], dict]],
          extra_metrics: Optional[dict] = None, meta: Optional[dict] = None) -> SuiteResult:
    """predictions[i] = (category or None for an error row, extra fields shown on a failure)."""
    y_true, y_pred, tagged, failures = [], [], [], []
    for row, (got, extra) in zip(rows, predictions):
        ok = got == row["expected"]
        y_true.append(row["expected"])
        y_pred.append(got if got is not None else "(error)")
        tagged.append((row.get("tags", []), ok))
        if not ok:
            failures.append({"id": row["id"], "text": row["text"], "expected": row["expected"],
                             "got": got if got is not None else "(error)", **extra, "tags": row.get("tags", [])})
    table = metrics.per_class(y_true, y_pred, CATEGORIES)
    f1s = [table[label]["f1"] for label in CATEGORIES if table[label]["support"]]
    return SuiteResult(
        name=name,
        n=len(rows),
        metrics={
            "accuracy": metrics.accuracy(ok for _, ok in tagged),
            "macro_f1": metrics.macro_f1(table),
            "min_class_f1": min(f1s) if f1s else 0.0,
            **(extra_metrics or {}),
        },
        failures=failures,
        details={"per_class": table, "confusion": metrics.confusion(y_true, y_pred, CATEGORIES),
                 "by_tag": metrics.accuracy_by_tag(tagged)},
        meta={"dataset": f"{DATASET}.jsonl", **(meta or {})},
    )


def run_simple(name: str, classify: Callable[[str], tuple[str, dict]], meta: dict) -> SuiteResult:
    rows = load_rows()
    return score(name, rows, [classify(row["text"]) for row in rows], meta=meta)

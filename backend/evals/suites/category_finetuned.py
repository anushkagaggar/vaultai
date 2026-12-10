"""category_finetuned suite: V8 rung 4, the fine-tuned encoder (app/ml/category_finetuned.py). Deterministic once
trained. Needs the git-ignored model folder, so BY_NAME_ONLY (not in CI). Same dataset and metrics as the other
category suites (category_common.py), plus low_confidence_rate and ms_per_call as for rung 3."""
from __future__ import annotations

import time

from app.ml import category_finetuned

from evals.suites import SuiteResult
from evals.suites.category_common import load_rows, score

NAME = "category_finetuned"
LOW_CONFIDENCE = 0.5


def run(options=None) -> SuiteResult:
    classifier = category_finetuned.load()
    rows = load_rows()
    predictions = classifier.predict([row["text"] for row in rows])
    timings = []
    for row in rows[:50]:
        started = time.perf_counter()
        classifier.predict([row["text"]])
        timings.append(time.perf_counter() - started)
    bundle = classifier.bundle
    meta = {"method": classifier.version, "encoder": classifier.encoder, "deterministic": True,
            "trained_at": bundle.get("trained_at"), "best_epoch": bundle.get("best_epoch"),
            "val_macro_f1": bundle.get("val_macro_f1"), "threshold": bundle.get("threshold"),
            "ms_per_call": round(1000 * sorted(timings)[len(timings) // 2], 1) if timings else None}
    low = sum(p < LOW_CONFIDENCE for _, p in predictions)
    return score(NAME, rows, [(label, {"probability": round(p, 3)}) for label, p in predictions],
                 extra_metrics={"low_confidence_rate": low / (len(rows) or 1)}, meta=meta)

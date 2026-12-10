"""category_embed_lr suite: V8 rung 3, frozen MiniLM embeddings + logistic regression (app/ml/category_embed_lr.py).
Deterministic once trained. Needs the trained model (training/category/baseline_embed_lr.py, git-ignored) and
scikit-learn, so it is NOT part of `--suite all` (CI) until the model is committed; run it by name.
See category_common.py for the dataset, label guide and metrics.

Extra metrics: low_confidence_rate (share of rows whose top probability is under LOW_CONFIDENCE, the rows a later
threshold would send to the fallback). Meta: ms_per_call, the median time of one single-text prediction."""
from __future__ import annotations

import time

from app.ml import category_embed_lr

from evals.suites import SuiteResult
from evals.suites.category_common import load_rows, score

NAME = "category_embed_lr"
LOW_CONFIDENCE = 0.5


def run(options=None) -> SuiteResult:
    classifier = category_embed_lr.load()
    rows = load_rows()
    predictions = classifier.predict([row["text"] for row in rows])
    timings = []
    for row in rows[:50]:
        started = time.perf_counter()
        classifier.predict([row["text"]])
        timings.append(time.perf_counter() - started)
    low = sum(probability < LOW_CONFIDENCE for _, probability in predictions)
    bundle = classifier.bundle
    meta = {"method": classifier.version, "encoder": classifier.encoder, "deterministic": True,
            "trained_at": bundle.get("trained_at"), "n_train": bundle.get("n_train"), "params": bundle.get("params"),
            "ms_per_call": round(1000 * sorted(timings)[len(timings) // 2], 1) if timings else None}
    return score(NAME, rows, [(label, {"probability": round(p, 3)}) for label, p in predictions],
                 extra_metrics={"low_confidence_rate": low / (len(rows) or 1)}, meta=meta)

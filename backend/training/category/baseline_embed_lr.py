"""V8 rung 3: train logistic regression on frozen MiniLM embeddings, pick C on validation, report on the test set.

    cd backend
    pip install -r requirements-train.txt                 # once: scikit-learn
    python -m training.category.prepare_data              # train.csv / val.csv must exist
    python -m training.category.baseline_embed_lr
    python -m training.category.baseline_embed_lr --encoder paraphrase-multilingual-MiniLM-L12-v2   # rung 3b

What happens, step by step:
  1. Embed every train, validation and test text with all-MiniLM-L6-v2 (frozen: its weights never change).
  2. For each C in C_GRID fit a logistic regression on TRAIN and score macro-F1 on VALIDATION. C is the inverse of the
     regularisation strength: small C = simpler model that may underfit, large C = fits train closely, may overfit.
     class_weight="balanced" makes a rare category count as much as a common one.
  3. Refit with the best C on train + validation, save to artifacts/embed_lr/model.joblib
     (another --encoder: artifacts/embed_lr__<encoder>/, so the two runs can be compared).
  4. Score that model ONCE on the test set (evals/datasets/category.jsonl): the scorecard (per-class precision, recall,
     F1 and the confusion matrix, same as the other rungs) and the time per single prediction.
The test set is never used to choose anything; looking at it to pick C would make the reported number optimistic.
Same numbers later, without retraining: python -m evals.run --suite category_embed_lr
(for another encoder, point CATEGORY_EMBED_LR_PATH at its model.joblib first).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from app.core.categories import CATEGORIES
from app.ml import category_embed_lr

from training.category.common import SEED, TRAIN_CSV, VAL_CSV, read_rows

VERSION = "embed_lr.v1"
C_GRID = (0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0)


def _fit(x, y, c: float):
    from sklearn.linear_model import LogisticRegression
    return LogisticRegression(C=c, class_weight="balanced", max_iter=5000, random_state=SEED).fit(x, y)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m training.category.baseline_embed_lr")
    parser.add_argument("--encoder", default=category_embed_lr.ENCODER,
                        help=f"sentence-transformers model (default {category_embed_lr.ENCODER}; "
                             f"multilingual: {category_embed_lr.MULTILINGUAL})")
    args = parser.parse_args(argv)
    OUT_DIR = category_embed_lr.artifact_dir(args.encoder)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        import joblib
        import numpy as np
        from sklearn.metrics import f1_score
    except ImportError:
        print("scikit-learn is missing: pip install -r requirements-train.txt", file=sys.stderr)
        return 2
    for path in (TRAIN_CSV, VAL_CSV):
        if not path.exists():
            print(f"{path} not found: run python -m training.category.prepare_data first.", file=sys.stderr)
            return 2

    from evals import report
    from evals.suites.category_common import load_rows, score

    train, val, test = read_rows(TRAIN_CSV), read_rows(VAL_CSV), load_rows()
    print(f"train {len(train)}, validation {len(val)}, test {len(test)} rows. Embedding (first run downloads the model)...")
    started = time.perf_counter()
    print(f"encoder: {args.encoder}")
    embed = category_embed_lr.encoder_embed(args.encoder)
    x_train, x_val = np.array(embed([r["text"] for r in train])), np.array(embed([r["text"] for r in val]))
    x_test = np.array(embed([r["text"] for r in test]))
    y_train, y_val = [r["label"] for r in train], [r["label"] for r in val]
    print(f"embedded in {time.perf_counter() - started:.1f} s; each text is {x_train.shape[1]} numbers.\n")

    print("| C | train macro-F1 | validation macro-F1 |\n|---|---|---|")
    scores = {}
    for c in C_GRID:
        model = _fit(x_train, y_train, c)
        train_f1 = f1_score(y_train, model.predict(x_train), average="macro")
        scores[c] = f1_score(y_val, model.predict(x_val), average="macro")
        print(f"| {c:g} | {train_f1:.3f} | {scores[c]:.3f} |")
    best_c = max(C_GRID, key=lambda c: (scores[c], -c))      # a tie goes to the simpler model
    print(f"\nBest C on validation: {best_c:g} ({scores[best_c]:.3f}). A train score far above validation = overfitting.")

    final = _fit(np.vstack([x_train, x_val]), y_train + y_val, best_c)
    if sorted(str(c) for c in final.classes_) != sorted(CATEGORIES):
        print(f"training data is missing a category: has {list(final.classes_)}", file=sys.stderr)
        return 1
    bundle = {"version": VERSION, "classifier": final, "labels": list(CATEGORIES),
              "encoder": args.encoder, "trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "params": {"C": best_c, "class_weight": "balanced", "seed": SEED},
              "n_train": len(train) + len(val)}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, OUT_DIR / "model.joblib")
    (OUT_DIR / "labels.json").write_text(json.dumps({"version": 1, "labels": list(CATEGORIES)}, indent=2), encoding="utf-8")

    # Test: once, with the saved model, through the same path the eval suite uses.
    classifier = category_embed_lr.load(OUT_DIR / "model.joblib")
    predictions = classifier.predict([r["text"] for r in test])
    timings = []
    for row in test[:50]:
        t0 = time.perf_counter()
        classifier.predict([row["text"]])
        timings.append(time.perf_counter() - t0)
    ms = 1000 * sorted(timings)[len(timings) // 2]
    result = score("category_embed_lr", test, [(label, {"probability": round(p, 3)}) for label, p in predictions],
                   extra_metrics={}, meta={"method": VERSION, "encoder": args.encoder, "C": best_c, "n_train": bundle["n_train"],
                                           "ms_per_call": round(ms, 1)})
    (OUT_DIR / "metrics.json").write_text(json.dumps({**result.metrics, **result.meta}, indent=2), encoding="utf-8")

    print("\n" + report.render_suite(result))
    print(f"Median time for one prediction: {ms:.1f} ms. Saved {OUT_DIR / 'model.joblib'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""category_hybrid suite: V8 rung 3 + 2 combined. The local embed+LR model (app/ml/category_embed_lr.py) answers when
its top probability is at least the threshold; below it, the row goes to the few-shot LLM (app/ml/category_llm.py).

The threshold is the one saved in the model, chosen on VALIDATION by training/category/baseline_embed_lr.py (override
with CATEGORY_HYBRID_THRESHOLD to explore, but a threshold picked by looking at this suite's score is tuned on the
test set). The model file: CATEGORY_EMBED_LR_PATH (default: the English MiniLM model).

LLM calls: --replay answers from the category_llm suite's recordings (same prompt, same texts, so every request is
already there); live calls Groq. --record / --record-missing are refused: they would replace category_llm.jsonl with
only the rows this suite sends. Re-record through the category_llm suite instead.

Extra metrics: llm_share (rows sent to the LLM = Groq calls saved: 1 - llm_share), local_accuracy (on the rows the
local model kept), error_rate (LLM calls that failed). Needs the trained model, so BY_NAME_ONLY (not in CI).
"""
from __future__ import annotations

import asyncio
import os
from typing import Optional

from app.ml import category_embed_lr, category_llm

from evals.recording import llm_calls
from evals.suites import SuiteResult
from evals.suites.category_common import load_rows, score

NAME = "category_hybrid"
RECORDINGS = "category_llm"


def threshold_for(bundle: dict) -> float:
    override = os.getenv("CATEGORY_HYBRID_THRESHOLD", "").strip()
    if override:
        return float(override)
    if "threshold" not in bundle:
        raise RuntimeError("this model has no saved threshold; retrain it with training.category.baseline_embed_lr")
    return float(bundle["threshold"])


async def _ask_llm(texts: list[str]) -> list[tuple[Optional[str], dict]]:
    out = []
    for text in texts:
        try:
            result = await category_llm.classify(text)
            out.append((result.category, {"route": "llm"}))
        except Exception as exc:                        # LLMError, ReplayMiss: scored as a wrong row
            out.append((None, {"route": "llm", "error": f"{type(exc).__name__}: {exc}"}))
    return out


def run(options=None) -> SuiteResult:
    mode = getattr(options, "llm_mode", "live")
    if mode in ("record", "update"):
        raise RuntimeError("category_hybrid replays the category_llm recordings; record with --suite category_llm")
    if mode != "replay" and not os.getenv("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set; use --replay to answer from the category_llm recordings.")

    classifier = category_embed_lr.load()
    threshold = threshold_for(classifier.bundle)
    rows = load_rows()
    local = classifier.predict([row["text"] for row in rows])
    sent = [i for i, (_, p) in enumerate(local) if p < threshold]

    with llm_calls(mode, RECORDINGS) as cassette:
        answers = asyncio.run(_ask_llm([rows[i]["text"] for i in sent]))
    predictions: list = [(label, {"route": "local", "probability": round(p, 3)}) for label, p in local]
    for i, answer in zip(sent, answers):
        predictions[i] = (answer[0], {**answer[1], "local_guess": local[i][0], "probability": round(local[i][1], 3)})

    n = len(rows) or 1
    sent_set = set(sent)
    kept = [i for i in range(len(rows)) if i not in sent_set]
    extra = {"llm_share": len(sent) / n,
             "local_accuracy": sum(local[i][0] == rows[i]["expected"] for i in kept) / (len(kept) or 1),
             "error_rate": sum(label is None for label, _ in answers) / n}
    meta = {"method": f"{classifier.version} + {category_llm.NODE}", "encoder": classifier.encoder,
            "threshold": threshold, "threshold_source": "env" if os.getenv("CATEGORY_HYBRID_THRESHOLD") else "model",
            "llm_model": category_llm.model_name(), "llm_mode": mode}
    if cassette is not None:
        meta["recordings"] = cassette.stats()
    return score(NAME, rows, predictions, extra_metrics=extra, meta=meta)

"""category_llm suite: V8 rung 2, a few-shot prompt to the LLM (app/ml/category_llm.py, app/prompts/category.py).
--record/--replay as for the other LLM suites. See category_common.py for the dataset, label guide and metrics.

Extra metrics: invalid_rate (replies that were not one of the categories; scored as Other), error_rate (calls that
failed or had no recording), ms_per_call (live runs only; replay timings mean nothing)."""
from __future__ import annotations

import asyncio
import os
import time

from app.ml import category_llm
from app.prompts import category as prompt

from evals.recording import llm_calls
from evals.suites import SuiteResult
from evals.suites.category_common import load_rows, score

NAME = "category_llm"
LIVE_PAUSE_S = 2.1          # stay under the free tier's ~30 requests per minute


async def _classify_all(rows: list[dict], pause_s: float) -> tuple[list, int, float]:
    out, invalid, call_seconds = [], 0, 0.0
    for index, row in enumerate(rows):
        if pause_s and index:
            await asyncio.sleep(pause_s)
        started = time.perf_counter()
        try:
            result = await category_llm.classify(row["text"])
            invalid += not result.valid
            out.append((result.category, {"reply": result.raw[:200]} if not result.valid else {}))
        except Exception as exc:                    # LLMError, ReplayMiss: scored as a wrong row
            out.append((None, {"error": f"{type(exc).__name__}: {exc}"}))
        call_seconds += time.perf_counter() - started
    return out, invalid, call_seconds


def run(options=None) -> SuiteResult:
    mode = getattr(options, "llm_mode", "live")
    if mode != "replay" and not os.getenv("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set (backend/.env or the shell); "
                           "it is needed to call the model. --replay needs no key.")
    rows = load_rows()
    started = time.perf_counter()
    with llm_calls(mode, NAME) as cassette:
        predictions, invalid, call_seconds = asyncio.run(
            _classify_all(rows, 0.0 if mode == "replay" else LIVE_PAUSE_S))
    errors = sum(got is None for got, _ in predictions)
    n = len(rows) or 1
    extra = {"invalid_rate": invalid / n, "error_rate": errors / n}
    meta = {"model": category_llm.model_name(), "prompt_version": prompt.VERSION, "llm_mode": mode,
            "method": "few-shot LLM", "seconds": round(time.perf_counter() - started, 1)}
    if mode != "replay":
        meta["ms_per_call"] = round(1000 * call_seconds / n)
    if cassette is not None:
        meta["recordings"] = cassette.stats()
    return score(NAME, rows, predictions, extra_metrics=extra, meta=meta)

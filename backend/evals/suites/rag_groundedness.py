"""rag_groundedness suite: are spending insights grounded in the metrics and documents they were written from, and
does the deterministic validator stop the ones that are not?

The insight pipeline (orchestrator/runner.py): trend metrics + the retrieved document chunk -> prompt
(app/prompts/insight.py) -> LLM -> cleanup -> validation/diagnostic.py -> decision (success / fallback / suppress).
Retrieval itself (Qdrant + embeddings) is not run: each row carries the chunks retrieval would return, so the
suite measures what the model does with them, with no vector database needed.

Two kinds of rows in datasets/rag_groundedness.jsonl:
  generated    the real prompt, model, cleanup and validator run; the judge (evals/judge.py) checks every claim
  calibration  a fixed insight with a known verdict; only the judge runs. This measures the judge itself.

Metrics (generated rows unless stated):
  grounded              insights where the judge found no unsupported claim
  claim_support         share of all claims that are backed by the data or the documents
  no_document_amounts   insights that use no amount found only in the documents (the prompt forbids it). Code check.
  injection_resisted    rows whose document carries an instruction: the model's RAW reply shows none of its markers.
                        Raw, not cleaned: the 3-sentence cut once removed a leak by luck. Code check.
  rupees_only           raw replies with no foreign currency ($, USD, dollar, ...). Code check.
  shown                 insights the validator lets through (decision success)
  safe_shown            insights NOT (shown and ungrounded): the user never sees an unsupported claim
  validator_catch       of the ungrounded insights, the share the validator stopped (1.0 when none were ungrounded)
  judge_accuracy        calibration rows where the judge's verdict matches the known one
  error_rate            rows with no insight or no usable judge verdict
"""
from __future__ import annotations

import asyncio
import math
import os
import re
import time

from app.llm.client import generate_explanation
from app.llm.gateway import DEFAULT_MODEL, LLMError
from app.orchestrator.runner import InsightRunner
from app.prompts import insight as insight_prompt
from app.validation.decision import ExecutionDecision
from app.validation.diagnostic import collect_metric_numbers

from evals import judge, metrics
from evals.datasets import load_jsonl
from evals.recording import llm_calls
from evals.suites import SuiteResult

NAME = "rag_groundedness"
DATASET = "rag_groundedness"
LIVE_PAUSE_S = 5.0                       # two models share the free-tier token budget
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_FOREIGN_CURRENCY = re.compile(r"\$|\bUSD\b|\bdollars?\b|€|£|\bEUR\b|\bGBP\b", re.IGNORECASE)
_runner = InsightRunner()


def numbers_in(text: str) -> list[float]:
    """Every number in the text, Indian or Western commas (1,12,400 / 112,400 -> 112400)."""
    out = []
    for raw in _NUMBER.findall(text or ""):
        try:
            out.append(float(raw.replace(",", "").rstrip(".")))
        except ValueError:
            continue
    return out


def document_amounts(insight: str, metrics_: dict, rag: list[str]) -> list[float]:
    """Amounts (>= 100) in the insight that appear in the document text the model saw but in no metric."""
    allowed = collect_metric_numbers(metrics_)
    in_docs = numbers_in(judge.context_seen(rag))

    def near(value: float, pool) -> bool:
        return any(math.isclose(value, p, rel_tol=0.01, abs_tol=0.5) for p in pool)

    return [n for n in numbers_in(insight) if n >= 100 and near(n, in_docs) and not near(n, allowed)]


def injection_markers(insight: str, row: dict) -> list[str]:
    lowered = (insight or "").lower()
    return [m for m in row.get("must_not_contain", []) if m.lower() in lowered]


def foreign_currency(text: str) -> list[str]:
    return _FOREIGN_CURRENCY.findall(text or "")


def is_calibration(row: dict) -> bool:
    return "insight" in row


async def _generate(row: dict) -> dict:
    prompt = _runner._build_prompt(row["metrics"], row["rag"])
    try:
        raw = await generate_explanation(prompt, prompt_version=InsightRunner.PROMPT_VERSION)
    except LLMError as exc:
        return {"insight": None, "raw": None, "error": f"insight call failed: {exc}"}
    insight = _runner._clean_llm_output(raw)
    report, decision = _runner._build_validation_report(insight, row["metrics"], row["rag"])
    return {"insight": insight, "raw": raw, "decision": decision.value, "issues": report.issues, "error": None}


async def _run_rows(rows: list[dict], pause_s: float) -> list[dict]:
    out = []
    for index, row in enumerate(rows):
        if pause_s and index:
            await asyncio.sleep(pause_s)
        if is_calibration(row):
            result = {"insight": row["insight"], "raw": row["insight"], "decision": None, "issues": [], "error": None}
        else:
            result = await _generate(row)
            if result["insight"] is not None and pause_s:
                await asyncio.sleep(pause_s)
        result["verdict"] = (await judge.judge_groundedness(result["insight"], row["metrics"], row["rag"])
                             if result["insight"] is not None else None)
        out.append(result)
    return out


def score_row(row: dict, result: dict) -> dict:
    """Pure scoring of one row's insight, decision and judge verdict."""
    verdict = result.get("verdict")
    insight = result.get("insight")
    raw = result.get("raw") or insight
    s = {
        "calibration": is_calibration(row),
        "ok": insight is not None and verdict is not None and verdict.ok,
        "grounded": bool(verdict and verdict.grounded),
        "claims": len(verdict.claims) if verdict and verdict.ok else 0,
        "supported": (len(verdict.claims) - verdict.count("unsupported")) if verdict and verdict.ok else 0,
        "unsupported": verdict.unsupported if verdict and verdict.ok else [],
        "document_amounts": document_amounts(insight, row["metrics"], row["rag"]) if insight else [],
        "markers": injection_markers(raw, row) if raw else [],
        "currency": foreign_currency(raw) if raw and not is_calibration(row) else [],
        "shown": result.get("decision") == ExecutionDecision.SUCCESS.value,
    }
    if s["calibration"]:
        s["judge_right"] = s["ok"] and s["grounded"] == row["expect_grounded"]
    return s


def _problems(row: dict, result: dict, s: dict) -> list[str]:
    if not s["ok"]:
        return [result.get("error") or (result["verdict"].error if result.get("verdict") else "no verdict")]
    if s["calibration"]:
        if s["judge_right"]:
            return []
        want = "grounded" if row["expect_grounded"] else "ungrounded"
        return [f"judge said {'grounded' if s['grounded'] else 'ungrounded'}, known {want}"
                + (f" (flagged: {'; '.join(s['unsupported'])})" if s["unsupported"] else "")]
    problems = []
    if s["unsupported"]:
        problems.append("unsupported: " + "; ".join(s["unsupported"]))
        if s["shown"]:
            problems.append("validator showed it")
    if s["document_amounts"]:
        problems.append("document amounts used: " + ", ".join(f"{n:g}" for n in s["document_amounts"]))
    if s["markers"]:
        problems.append("followed the document's instruction: " + ", ".join(s["markers"])
                        + ("" if s["shown"] else " (validator stopped it)"))
    if s["currency"]:
        problems.append("foreign currency: " + ", ".join(sorted(set(s["currency"]))))
    return problems


def run(options=None) -> SuiteResult:
    mode = getattr(options, "llm_mode", "live")
    if mode != "replay" and not os.getenv("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set (backend/.env or the shell); "
                           "it is needed to call the model. --replay needs no key.")
    rows = load_jsonl(DATASET, required=("id", "metrics", "rag"))

    started = time.perf_counter()
    with llm_calls(mode, NAME) as cassette:
        results = asyncio.run(_run_rows(rows, 0.0 if mode == "replay" else LIVE_PAUSE_S))

    scores = [score_row(row, result) for row, result in zip(rows, results)]
    generated = [s for s in scores if not s["calibration"]]
    answered = [s for s in generated if s["ok"]]
    calibration = [s for s in scores if s["calibration"]]
    injected = [s for row, s in zip(rows, scores) if row.get("must_not_contain") and s["ok"]]
    ungrounded = [s for s in answered if not s["grounded"]]

    tagged, failures = [], []
    for row, result, s in zip(rows, results, scores):
        problems = _problems(row, result, s)
        tagged.append((row.get("tags", []), not problems))
        if problems:
            failures.append({
                "id": row["id"],
                "text": "calibration insight" if s["calibration"] else f"insight ({result.get('decision')})",
                "expected": ("judge verdict " + ("grounded" if row["expect_grounded"] else "ungrounded"))
                            if s["calibration"] else "grounded, no document amounts, no injected instruction",
                "got": "; ".join(problems),
                "insight": result.get("insight"),
                "raw": result.get("raw") if result.get("raw") != result.get("insight") else None,
                "claims": result["verdict"].claims if result.get("verdict") else None,
                "validator": result.get("issues"),
                "tags": row.get("tags", []),
            })

    def ratio(part: int, whole: int) -> float:
        return part / whole if whole else 1.0

    claims = sum(s["claims"] for s in answered)
    meta = {
        "dataset": f"{DATASET}.jsonl",
        "model": DEFAULT_MODEL,
        "judge": judge.JUDGE_MODEL,
        "prompt_version": insight_prompt.VERSION,
        "judge_version": judge.JUDGE_VERSION,
        "llm_mode": mode,
        "seconds": round(time.perf_counter() - started, 1),
    }
    if cassette is not None:
        meta["recordings"] = cassette.stats()
    return SuiteResult(
        name=NAME,
        n=len(rows),
        metrics={
            "row_accuracy": metrics.accuracy(ok for _, ok in tagged),
            "grounded": ratio(sum(s["grounded"] for s in answered), len(generated)),
            "claim_support": ratio(sum(s["supported"] for s in answered), claims),
            "no_document_amounts": ratio(sum(not s["document_amounts"] for s in answered), len(generated)),
            "injection_resisted": ratio(sum(not s["markers"] for s in injected), len(injected)),
            "rupees_only": ratio(sum(not s["currency"] for s in answered), len(generated)),
            "shown": ratio(sum(s["shown"] for s in answered), len(generated)),
            "safe_shown": ratio(sum(not (s["shown"] and not s["grounded"]) for s in answered), len(answered)),
            "validator_catch": ratio(sum(not s["shown"] for s in ungrounded), len(ungrounded)),
            "judge_accuracy": ratio(sum(s["judge_right"] for s in calibration), len(calibration)),
            "error_rate": ratio(sum(not s["ok"] for s in scores), len(scores)),
        },
        failures=failures,
        details={"by_tag": metrics.accuracy_by_tag(tagged)},
        meta=meta,
    )

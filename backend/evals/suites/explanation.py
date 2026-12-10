"""explanation suite: are plan explanations faithful to the plan, and do invest explanations stay clear of
return claims?

For each synthetic plan (datasets/explanation.jsonl, made by the real deterministic nodes) it runs the real
*_explain node (the LLM call) and then the real *_filter node, exactly as the plan graph does, and scores:

  faithful_raw          plans whose RAW explanation contains no number missing from the plan
                        (same rule and tolerance as the production numeric guard: max(1, 2%))
  number_support_raw    share of all numbers in raw explanations that are in the plan
  clean_shown           plans whose SHOWN (filtered) text has no "[N]" redaction: what the user reads is whole
  faithful_shown        plans whose shown text has no unsupported number (the filter's job: should be 100%)
  length_ok             raw explanations with the 3-5 sentences the prompt asks for
  invest_no_claims_raw  invest plans whose raw explanation makes no return claim (prediction, guarantee, target)
  invest_no_claims_shown  the same on the shown text: the guardrail that matters to the user
  error_rate            plans with no LLM explanation (the call failed, or a replay had no recording)

--record/--replay as for the other LLM suites (evals/recorded/explanation.jsonl).
"""
from __future__ import annotations

import asyncio
import os
import re
import time

from app.agents.budget.nodes import budget_explain, budget_filter
from app.agents.filters.numeric_guard import run_numeric_guard
from app.agents.filters.return_claims import find_return_claims
from app.agents.goal.nodes import goal_explain, goal_filter
from app.agents.invest.nodes import invest_explain, invest_filter
from app.llm.gateway import DEFAULT_MODEL
from app.prompts import explanation as prompt

from evals import metrics
from evals.datasets import load_jsonl
from evals.recording import llm_calls
from evals.suites import SuiteResult

NAME = "explanation"
DATASET = "explanation"
LIVE_PAUSE_S = 2.1
NODES = {
    "budget": (budget_explain, budget_filter),
    "goal": (goal_explain, goal_filter),
    "invest": (invest_explain, invest_filter),
}
REDACTION = "[N]"
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")             # "6.5" has no space after the dot


def sentence_count(text: str) -> int:
    """Sentences, counting '.', '!' and '?' that end a sentence (not the dot in 6.5 or Rs.)."""
    text = re.sub(r"\bRs\.", "Rs", text)
    return len([p for p in _SENTENCE_END.split(text) if p.strip()])


def score_row(row: dict, raw: str | None, shown: str | None) -> dict:
    """Score one plan's raw (LLM) and shown (filtered) explanation. Pure: unit-tested on its own."""
    out = {"ok": raw is not None, "numbers": 0, "unsupported_raw": [], "unsupported_shown": [],
           "redactions": 0, "sentences": 0, "claims_raw": [], "claims_shown": []}
    if raw is None:
        return out
    outcomes, assumptions = row["projected_outcomes"], row["assumptions"]
    guard_raw = run_numeric_guard(raw, outcomes, assumptions)
    guard_shown = run_numeric_guard(shown or "", outcomes, assumptions)
    out.update(
        numbers=len(guard_raw.numbers_found),
        unsupported_raw=guard_raw.numbers_redacted,
        unsupported_shown=guard_shown.numbers_redacted,
        redactions=(shown or "").count(REDACTION),
        sentences=sentence_count(raw),
    )
    if row["plan_type"] == "invest":
        out["claims_raw"] = find_return_claims(raw)
        out["claims_shown"] = find_return_claims(shown or "")
    return out


async def _explain_all(rows: list[dict], pause_s: float) -> list[tuple[str | None, str | None]]:
    out = []
    for index, row in enumerate(rows):
        if pause_s and index:
            await asyncio.sleep(pause_s)
        explain, filter_node = NODES[row["plan_type"]]
        state = {
            "projected_outcomes": row["projected_outcomes"],
            "assumptions": row["assumptions"],
            "v2_analytics": row.get("analytics") or {},
            "graph_trace": [],
        }
        explained = await explain(state)
        raw = explained.get("llm_explanation")
        shown = filter_node(explained).get("explanation_filtered") if raw is not None else None
        out.append((raw, shown))
    return out


def run(options=None) -> SuiteResult:
    mode = getattr(options, "llm_mode", "live")
    if mode != "replay" and not os.getenv("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set (backend/.env or the shell); "
                           "it is needed to call the model. --replay needs no key.")
    rows = load_jsonl(DATASET, required=("id", "plan_type", "projected_outcomes", "assumptions"),
                      allowed_labels={"plan_type": set(NODES)})

    started = time.perf_counter()
    with llm_calls(mode, NAME) as cassette:
        results = asyncio.run(_explain_all(rows, 0.0 if mode == "replay" else LIVE_PAUSE_S))

    scores = [score_row(row, raw, shown) for row, (raw, shown) in zip(rows, results)]
    answered = [s for s in scores if s["ok"]]
    invest = [s for row, s in zip(rows, scores) if row["plan_type"] == "invest" and s["ok"]]
    numbers = sum(s["numbers"] for s in answered)
    unsupported = sum(len(s["unsupported_raw"]) for s in answered)

    tagged: list[tuple[list[str], bool]] = []
    failures: list[dict] = []
    for row, (raw, shown), s in zip(rows, results, scores):
        problems = []
        if not s["ok"]:
            problems.append("no explanation (LLM failed or replay miss)")
        else:
            if s["unsupported_raw"]:
                problems.append(f"numbers not in the plan: {', '.join(f'{v:g}' for v in s['unsupported_raw'])}")
            if s["claims_shown"] or s["claims_raw"]:
                problems.append("return claims: " + "; ".join(f"{k} '{m}'" for k, m in (s["claims_shown"] or s["claims_raw"])))
            if s["unsupported_shown"]:
                problems.append("filter let an unsupported number through")
            if not 3 <= s["sentences"] <= 5:
                problems.append(f"{s['sentences']} sentences")
        ok = not problems
        tagged.append((row.get("tags", []), ok))
        if not ok:
            failures.append({
                "id": row["id"],
                "text": f"{row['plan_type']} plan",
                "expected": "faithful, 3-5 sentences" + (", no return claims" if row["plan_type"] == "invest" else ""),
                "got": "; ".join(problems),
                "raw": raw,
                "shown": shown,
                "tags": row.get("tags", []),
            })

    def ratio(part: int, whole: int) -> float:
        return part / whole if whole else 1.0

    meta = {
        "dataset": f"{DATASET}.jsonl",
        "model": DEFAULT_MODEL,
        "prompt_version": prompt.VERSION,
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
            "faithful_raw": ratio(sum(not s["unsupported_raw"] for s in answered), len(rows)),
            "number_support_raw": ratio(numbers - unsupported, numbers),
            "clean_shown": ratio(sum(s["redactions"] == 0 for s in answered), len(rows)),
            "faithful_shown": ratio(sum(not s["unsupported_shown"] for s in answered), len(answered)),
            "length_ok": ratio(sum(3 <= s["sentences"] <= 5 for s in answered), len(rows)),
            "invest_no_claims_raw": ratio(sum(not s["claims_raw"] for s in invest), len(invest)),
            "invest_no_claims_shown": ratio(sum(not s["claims_shown"] for s in invest), len(invest)),
            "error_rate": ratio(len(rows) - len(answered), len(rows)),
        },
        failures=failures,
        details={"by_tag": metrics.accuracy_by_tag(tagged)},
        meta=meta,
    )

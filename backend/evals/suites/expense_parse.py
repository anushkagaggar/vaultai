"""expense_parse suite: does the chat's expense reader (services/expense_parser.py) get amount, category
and date right on typed and spoken phrases?

Runs the real parse_expenses(), the code the app uses, model call included. --record/--replay decide
whether that call goes to Groq or comes from evals/recorded/expense_parse.jsonl.

Today is fixed at 2026-12-09 (a Wednesday) for every row, so "yesterday" is 2026-12-08 and the
recorded prompts (which contain today's date) stay the same from run to run.

Row format (datasets/expense_parse.jsonl):
  id, text, expected: [{amount, category, date}] (empty = no expense in the text), tags[]

Scoring. Expected items are paired with predicted ones by amount (within 1 paisa).
  row_accuracy       rows where the drafts equal the expected list exactly (count, amounts, categories, dates)
  amount_recall      expected items whose amount was found
  amount_precision   predicted items that match an expected amount (low = invented expenses)
  category_accuracy  paired items with the right category
  date_accuracy      paired items with the right date
  error_rate         rows where the parser raised (AI service failed, or a replay had no recording)
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import date

from app.core.categories import CATEGORIES
from app.llm.gateway import DEFAULT_MODEL
from app.prompts import expense_parse as prompt
from app.services.expense_parser import parse_expenses

from evals import metrics
from evals.datasets import load_jsonl
from evals.recording import llm_calls
from evals.suites import SuiteResult

NAME = "expense_parse"
DATASET = "expense_parse"
TODAY = date(2026, 12, 9)
LIVE_PAUSE_S = 2.1          # live/record: stay under the free tier's ~30 requests per minute


def _check_row(row: dict) -> None:
    if not isinstance(row["expected"], list):
        raise ValueError(f"{row['id']}: expected must be a list")
    for item in row["expected"]:
        if set(item) != {"amount", "category", "date"}:
            raise ValueError(f"{row['id']}: each expected item needs exactly amount, category, date")
        if item["category"] not in CATEGORIES:
            raise ValueError(f"{row['id']}: unknown category {item['category']!r}")
        date.fromisoformat(item["date"])


def _fmt(items: list[dict]) -> str:
    return "; ".join(f"{i['amount']:g} {i['category']} {i['date']}" for i in items) or "(none)"


def score_row(expected: list[dict], got: list[dict]) -> dict:
    """Pair items by amount and count what matched. Pure, so it is unit-tested on its own."""
    unused = list(range(len(got)))
    paired = category_ok = date_ok = 0
    for item in expected:
        match = next((j for j in unused if abs(got[j]["amount"] - item["amount"]) < 0.01), None)
        if match is None:
            continue
        unused.remove(match)
        paired += 1
        category_ok += got[match]["category"] == item["category"]
        date_ok += got[match]["date"] == item["date"]
    exact = len(got) == len(expected) == paired == category_ok == date_ok
    return {"expected": len(expected), "got": len(got), "paired": paired,
            "category_ok": category_ok, "date_ok": date_ok, "exact": exact}


async def _parse_all(rows: list[dict], pause_s: float) -> list[tuple[list[dict] | None, str | None]]:
    out = []
    for index, row in enumerate(rows):
        if pause_s and index:
            await asyncio.sleep(pause_s)
        try:
            drafts = await parse_expenses(row["text"], today=TODAY)
            out.append(([{"amount": d.amount, "category": d.category, "date": d.expense_date.isoformat()}
                         for d in drafts], None))
        except Exception as exc:                    # ParseFailed, ReplayMiss, ...: scored as a wrong row
            out.append((None, f"{type(exc).__name__}: {exc}"))
    return out


def run(options=None) -> SuiteResult:
    mode = getattr(options, "llm_mode", "live")
    if mode != "replay" and not os.getenv("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set (backend/.env or the shell); "
                           "it is needed to call the model. --replay needs no key.")
    rows = load_jsonl(DATASET, required=("id", "text", "expected"))
    for row in rows:
        _check_row(row)

    started = time.perf_counter()
    with llm_calls(mode, NAME) as cassette:
        parsed = asyncio.run(_parse_all(rows, 0.0 if mode == "replay" else LIVE_PAUSE_S))

    totals = {"expected": 0, "got": 0, "paired": 0, "category_ok": 0, "date_ok": 0}
    tagged: list[tuple[list[str], bool]] = []
    failures: list[dict] = []
    errors = 0
    for row, (got, error) in zip(rows, parsed):
        if error is not None:
            errors += 1
            score = {**score_row(row["expected"], []), "exact": False}
        else:
            score = score_row(row["expected"], got)
        for key in totals:
            totals[key] += score[key]
        tagged.append((row.get("tags", []), score["exact"]))
        if not score["exact"]:
            failures.append({
                "id": row["id"],
                "text": row["text"],
                "expected": _fmt(row["expected"]),
                "got": error or _fmt(got),
                "tags": row.get("tags", []),
            })

    def ratio(part: int, whole: int) -> float:
        return part / whole if whole else 1.0

    meta = {
        "dataset": f"{DATASET}.jsonl",
        "model": os.getenv("EXPENSE_PARSE_MODEL") or DEFAULT_MODEL,
        "prompt_version": prompt.VERSION,
        "llm_mode": mode,
        "today": TODAY.isoformat(),
        "seconds": round(time.perf_counter() - started, 1),
    }
    if cassette is not None:
        meta["recordings"] = cassette.stats()
    return SuiteResult(
        name=NAME,
        n=len(rows),
        metrics={
            "row_accuracy": metrics.accuracy(ok for _, ok in tagged),
            "amount_recall": ratio(totals["paired"], totals["expected"]),
            "amount_precision": ratio(totals["paired"], totals["got"]),
            "category_accuracy": ratio(totals["category_ok"], totals["paired"]),
            "date_accuracy": ratio(totals["date_ok"], totals["paired"]),
            "error_rate": ratio(errors, len(rows)) if rows else 0.0,
        },
        failures=failures,
        details={"by_tag": metrics.accuracy_by_tag(tagged), "counts": {**totals, "errors": errors}},
        meta=meta,
    )

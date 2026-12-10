"""bill_extract suite: does the bill scanner (services/bill_extractor.py) read bills correctly?

Runs the real extract_bill() -> build_draft() path, model call, repair attempt and code checks included.
--record/--replay decide whether the model calls go to Groq or come from evals/recorded/bill_extract.jsonl.

Rows today are SYNTHETIC text-layer bills (what pypdf extracts from a PDF), so they are safe to commit.
Real bills (photos, handwriting, the V5 30-bill set) come later and must NOT be recorded into a
committed cassette: they hold personal data.

Today is fixed at 2026-12-09.

Row format (datasets/bill_extract.jsonl):
  id, text, tags[], expected:
    merchant   string, list of accepted names, or null (no merchant / not a bill)
    bill_date  "YYYY-MM-DD", list of accepted dates, or null
    currency   ISO code ("INR" unless the bill says otherwise)
    total      number (within 1 rupee) or null
    items      [{description, amount}] (goods only: no tax, fee, discount or total lines), or null = not scored

Metrics
  row_accuracy        everything below right for the row
  total_accuracy      total within 1 rupee
  date_accuracy       bill date exact (or null when there is none)
  merchant_accuracy   loose name match (case, punctuation and suffixes ignored)
  currency_accuracy
  item_recall         expected item amounts found (within 1 rupee)
  item_precision      found items that are real (the "Taxes and charges" line the code adds is not counted)
  json_first_try      rows whose first model reply was usable JSON (no repair call needed)
  error_rate          rows where extraction failed (ExtractionFailed, or a replay with no recording)
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import date
from difflib import SequenceMatcher
from typing import Any, Optional

from app.llm import gateway
from app.llm.gateway import DEFAULT_MODEL
from app.prompts import bill_extract as prompt
from app.services.bill_extractor import NODE, TAX_LINE_DESCRIPTION, extract_bill
from app.services.bill_reader import BillContent

from evals import metrics
from evals.datasets import load_jsonl
from evals.recording import llm_calls
from evals.suites import SuiteResult

NAME = "bill_extract"
DATASET = "bill_extract"
TODAY = date(2026, 12, 9)
LIVE_PAUSE_S = 4.0          # bills are long prompts: stay well under the free tier's tokens per minute
TOLERANCE = 1.0             # rupees, for totals and item amounts
CHECKS = ("total", "date", "merchant", "currency")


def _alternatives(value: Any) -> list:
    return value if isinstance(value, list) else [value]


def _norm_name(name: str) -> str:
    name = re.sub(r"[^a-z0-9 ]+", " ", name.lower())
    name = re.sub(r"\b(pvt|ltd|private|limited|co|inc|the)\b", " ", name)
    return " ".join(name.split())


def merchant_matches(expected: Any, got: Optional[str]) -> bool:
    if expected is None:
        return not got
    if not got:
        return False
    g = _norm_name(got)
    for option in _alternatives(expected):
        e = _norm_name(option)
        if not e or not g:
            continue
        if e == g or (min(len(e), len(g)) >= 4 and (e in g or g in e)):
            return True
        if SequenceMatcher(None, e, g).ratio() >= 0.85:
            return True
    return False


def score_row(expected: dict, draft: Optional[dict]) -> dict:
    """Score one bill. `draft` is {merchant, bill_date, currency, total, items: [{description, amount}]},
    or None when extraction failed. Pure, so it is unit-tested on its own."""
    exp_items = expected.get("items")
    scored_items = exp_items is not None
    out = {"total": False, "date": False, "merchant": False, "currency": False,
           "items_expected": len(exp_items) if scored_items else 0, "items_got": 0, "items_paired": 0,
           "items_ok": not scored_items, "exact": False}
    if draft is None:
        return out

    total = draft.get("total")
    out["total"] = (total is None) if expected["total"] is None else (
        total is not None and abs(total - expected["total"]) <= TOLERANCE)
    out["date"] = draft.get("bill_date") in _alternatives(expected["bill_date"])
    out["merchant"] = merchant_matches(expected["merchant"], draft.get("merchant"))
    out["currency"] = (draft.get("currency") or "INR") == expected.get("currency", "INR")

    if scored_items:
        got = [i["amount"] for i in draft.get("items", []) if i.get("description") != TAX_LINE_DESCRIPTION]
        unused = list(range(len(got)))
        for item in exp_items:
            match = next((j for j in unused if abs(got[j] - item["amount"]) <= TOLERANCE), None)
            if match is not None:
                unused.remove(match)
                out["items_paired"] += 1
        out["items_got"] = len(got)
        out["items_ok"] = out["items_paired"] == len(exp_items) == len(got)
    out["exact"] = all(out[c] for c in CHECKS) and out["items_ok"]
    return out


def _check_row(row: dict) -> None:
    exp = row["expected"]
    missing = {"merchant", "bill_date", "currency", "total", "items"} - set(exp)
    if missing:
        raise ValueError(f"{row['id']}: expected is missing {sorted(missing)}")
    for value in _alternatives(exp["bill_date"]):
        if value is not None:
            date.fromisoformat(value)
    for item in exp["items"] or []:
        if set(item) != {"description", "amount"}:
            raise ValueError(f"{row['id']}: items need description and amount")


def _draft_dict(draft) -> dict:
    return {
        "merchant": draft.merchant,
        "bill_date": draft.bill_date.isoformat() if draft.bill_date else None,
        "currency": draft.currency,
        "total": draft.total,
        "items": [{"description": i.description, "amount": i.amount} for i in draft.items],
    }


def _fmt(d: Optional[dict]) -> str:
    if d is None:
        return "(none)"
    items = d.get("items")
    amounts = "not scored" if items is None else ", ".join(f"{i['amount']:g}" for i in items) or "-"
    return (f"merchant={d.get('merchant')!r} date={d.get('bill_date')} {d.get('currency')} "
            f"total={d.get('total')} items=[{amounts}]")


async def _extract_all(rows: list[dict], pause_s: float) -> list[tuple[Optional[dict], Optional[str], int]]:
    """(draft, error, number of model calls) per row. The call count shows whether a repair was needed."""
    calls = {"n": 0}

    def count(record) -> None:
        if record.node == NODE:
            calls["n"] += 1

    gateway.add_observer(count)
    out = []
    try:
        for index, row in enumerate(rows):
            if pause_s and index:
                await asyncio.sleep(pause_s)
            calls["n"] = 0
            content = BillContent(source="pdf_text", pages=1, text=row["text"])
            try:
                draft = await extract_bill(content, TODAY)
                out.append((_draft_dict(draft), None, calls["n"]))
            except Exception as exc:                # ExtractionFailed, ReplayMiss, ...: a wrong row
                out.append((None, f"{type(exc).__name__}: {exc}", calls["n"]))
    finally:
        gateway.remove_observer(count)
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
        results = asyncio.run(_extract_all(rows, 0.0 if mode == "replay" else LIVE_PAUSE_S))

    counts = {c: 0 for c in CHECKS}
    items = {"expected": 0, "got": 0, "paired": 0}
    tagged: list[tuple[list[str], bool]] = []
    failures: list[dict] = []
    errors = first_try = 0
    for row, (draft, error, n_calls) in zip(rows, results):
        score = score_row(row["expected"], draft)
        errors += error is not None
        first_try += error is None and n_calls == 1
        for c in CHECKS:
            counts[c] += score[c]
        items["expected"] += score["items_expected"]
        items["got"] += score["items_got"]
        items["paired"] += score["items_paired"]
        tagged.append((row.get("tags", []), score["exact"]))
        if not score["exact"]:
            wrong = [c for c in CHECKS if not score[c]] + ([] if score["items_ok"] else ["items"])
            failures.append({
                "id": row["id"],
                "text": row["text"].splitlines()[0],
                "expected": _fmt(row["expected"]),
                "got": error or f"{_fmt(draft)}  (wrong: {', '.join(wrong)})",
                "tags": row.get("tags", []),
            })

    n = len(rows)

    def ratio(part: int, whole: int) -> float:
        return part / whole if whole else 1.0

    meta = {
        "dataset": f"{DATASET}.jsonl",
        "model": os.getenv("BILL_EXTRACT_MODEL") or DEFAULT_MODEL,
        "prompt_version": prompt.VERSION,
        "llm_mode": mode,
        "today": TODAY.isoformat(),
        "seconds": round(time.perf_counter() - started, 1),
    }
    if cassette is not None:
        meta["recordings"] = cassette.stats()
    return SuiteResult(
        name=NAME,
        n=n,
        metrics={
            "row_accuracy": metrics.accuracy(ok for _, ok in tagged),
            "total_accuracy": ratio(counts["total"], n),
            "date_accuracy": ratio(counts["date"], n),
            "merchant_accuracy": ratio(counts["merchant"], n),
            "currency_accuracy": ratio(counts["currency"], n),
            "item_recall": ratio(items["paired"], items["expected"]),
            "item_precision": ratio(items["paired"], items["got"]),
            "json_first_try": ratio(first_try, n),
            "error_rate": ratio(errors, n),
        },
        failures=failures,
        details={"by_tag": metrics.accuracy_by_tag(tagged), "counts": {**counts, **items, "errors": errors}},
        meta=meta,
    )

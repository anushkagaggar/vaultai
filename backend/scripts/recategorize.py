"""V8: what would the category model change in my existing expenses? A DRY-RUN REPORT. It never writes.

    cd backend
    python -m scripts.recategorize --email you@example.com                  # the fine-tuned model (local, free)
    python -m scripts.recategorize --email you@example.com --model llm --limit 100   # the LLM (uses Groq quota)

Reads one user's expenses from DATABASE_URL inside a READ ONLY transaction (the database itself refuses any write),
asks ONE model (no fallback chain, so the report says what that model thinks) for each description, and writes a
row-by-row CSV to training/category/data/private/recategorize_report.csv (git-ignored: it holds your descriptions).
The console shows only counts, never descriptions.

Each row gets a verdict:
  same          the model agrees with the stored category
  change        the model would pick another category, confidently
  unsure        it would pick another category, but below the review threshold (or no keyword matched)
  not_in_7      the stored category is free text from before the 7 categories; "suggested" is where it would go
  no_text       no description to classify (skipped)
  error         the model could not answer this row (e.g. an LLM timeout)

Nothing here updates a row. If you decide to change old rows, do it yourself, row by row, from the CSV.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from collections import Counter
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Awaitable, Callable, Optional

from app.core.categories import CATEGORIES, is_known_category, normalize_category
from app.ml import category_model

REPORT_CSV = Path(__file__).resolve().parents[1] / "training" / "category" / "data" / "private" / "recategorize_report.csv"
LOCAL_BATCH = 64
VERDICTS = ("same", "change", "unsure", "not_in_7", "no_text", "error")


@dataclass
class ReportRow:
    id: int
    expense_date: str
    amount: float
    description: str
    stored: str
    suggested: str = ""
    confidence: Optional[float] = None
    verdict: str = ""


Predict = Callable[[list[str]], Awaitable[list[Optional[category_model.Suggestion]]]]


def verdict(stored: str, suggestion: Optional[category_model.Suggestion]) -> str:
    if suggestion is None:
        return "error"
    if not is_known_category(stored):
        return "not_in_7"
    if normalize_category(stored) == suggestion.category:
        return "same"
    return "unsure" if suggestion.needs_review else "change"


async def build_report(expenses: list[dict], predict: Predict) -> list[ReportRow]:
    """expenses: dicts with id, expense_date, amount, description, category (as stored)."""
    rows = [ReportRow(id=e["id"], expense_date=str(e["expense_date"]), amount=float(e["amount"]),
                      description=" ".join((e["description"] or "").split()), stored=e["category"] or "")
            for e in expenses]
    todo = [r for r in rows if r.description]
    for row in rows:
        if not row.description:
            row.verdict = "no_text"
    suggestions = await predict([r.description for r in todo])
    for row, suggestion in zip(todo, suggestions):
        if suggestion is not None:
            row.suggested, row.confidence = suggestion.category, suggestion.confidence
        row.verdict = verdict(row.stored, suggestion)
    return rows


def predictor(model: str) -> Predict:
    """A batch predictor for one model. Local models predict in batches; the LLM one row at a time."""
    if model in category_model.LOADERS:
        threshold = category_model.config().review_threshold
        local = category_model.local_model(model)            # raises ModelUnavailable now, before any work

        async def predict_local(texts: list[str]):
            out = []
            for start in range(0, len(texts), LOCAL_BATCH):
                batch = await asyncio.to_thread(local.predict, texts[start:start + LOCAL_BATCH])
                out += [category_model.Suggestion(c, round(p, 4), model, p < threshold) for c, p in batch]
            return out
        return predict_local

    async def predict_one_by_one(texts: list[str]):
        out = []
        for text in texts:
            try:
                out.append(await category_model.ask(model, text))
            except Exception as exc:                     # one failed row must not end the report
                print(f"  row failed: {type(exc).__name__}", file=sys.stderr)
                out.append(None)
        return out
    return predict_one_by_one


def summary(rows: list[ReportRow]) -> str:
    """Counts only (no descriptions): verdicts, the moves stored -> suggested, and the money each move carries."""
    verdicts = Counter(r.verdict for r in rows)
    lines = [f"{len(rows)} expenses: " + ", ".join(f"{v} {verdicts[v]}" for v in VERDICTS if verdicts[v])]
    moves: Counter = Counter()
    money: Counter = Counter()
    for r in rows:
        if r.verdict in ("change", "unsure", "not_in_7"):
            key = (r.stored or "(empty)", r.suggested, r.verdict)
            moves[key] += 1
            money[key] += r.amount
    if moves:
        lines.append("")
        lines.append(f"{'stored':<16} {'suggested':<14} {'verdict':<9} {'rows':>5} {'amount':>12}")
        for (stored, suggested, kind), count in sorted(moves.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"{stored[:16]:<16} {suggested:<14} {kind:<9} {count:>5} {money[(stored, suggested, kind)]:>12,.2f}")
    return "\n".join(lines)


def write_report(rows: list[ReportRow], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:          # utf-8-sig: Excel reads Hindi correctly
        writer = csv.DictWriter(handle, fieldnames=[f.name for f in fields(ReportRow)])
        writer.writeheader()
        for row in rows:
            writer.writerow({f.name: getattr(row, f.name) for f in fields(ReportRow)})


def load_expenses(email: str, limit: Optional[int]) -> Optional[list[dict]]:
    """One user's expenses, newest first, read in a READ ONLY transaction. None if there is no such user."""
    from sqlalchemy import text as sql

    from app.database import get_sync_engine

    with get_sync_engine().connect() as conn:
        with conn.begin():
            conn.execute(sql("SET TRANSACTION READ ONLY"))             # Postgres refuses any write after this
            user_id = conn.execute(sql("SELECT id FROM users WHERE lower(email) = lower(:e)"), {"e": email}).scalar()
            if user_id is None:
                return None
            query = ("SELECT id, expense_date, amount, description, category FROM expenses WHERE user_id = :u "
                     "ORDER BY expense_date DESC, id DESC")
            params: dict = {"u": user_id}
            if limit:
                query += " LIMIT :n"
                params["n"] = limit
            return [dict(r._mapping) for r in conn.execute(sql(query), params)]


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--email", required=True, help="whose expenses to report on")
    parser.add_argument("--model", default="finetuned", choices=category_model.MODELS,
                        help="the one model to ask (default finetuned: local and free; llm uses Groq quota)")
    parser.add_argument("--limit", type=int, default=None, help="only the newest N expenses")
    parser.add_argument("--out", type=Path, default=REPORT_CSV, help="where to write the row-by-row CSV")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")

    from training.category.common import load_env
    load_env()

    expenses = load_expenses(args.email, args.limit)
    if expenses is None:
        print(f"No user with email {args.email}.", file=sys.stderr)
        return 2
    try:
        predict = predictor(args.model)
    except category_model.ModelUnavailable as exc:
        print(f"{exc}. Train or download it first (training/category/README.md), or pick another --model.",
              file=sys.stderr)
        return 2

    rows = asyncio.run(build_report(expenses, predict))
    write_report(rows, args.out)
    print(f"Model: {args.model}. Categories: {', '.join(CATEGORIES)}.")
    print(summary(rows))
    print(f"\nRow by row: {args.out}  (private: holds your descriptions). Nothing in the database was changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

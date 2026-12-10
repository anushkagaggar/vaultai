"""Build the V8 training data: export, clean, de-duplicate, keep the test set out, split.

    cd backend
    python -m training.category.prepare_data --export --email you@example.com   # 1. your rows -> data/private/export.csv
    python -m training.category.prepare_data                                    # 2. build train.csv and val.csv

Step 1 reads the database in DATABASE_URL (read-only): the descriptions of your expenses whose category is one of the 7,
and your corrections from category_feedback (a correction wins over the stored category for the same text). Long digit
runs (phone, account and UPI reference numbers) and anything with an @ (emails, UPI ids) are removed from the text. The
file stays on this machine (data/private/ is git-ignored); open it in a spreadsheet and fix wrong labels if you like.

Step 2 merges data/synthetic.csv (rows with keep = y) and data/private/export.csv if present, then:
  - drops rows that match a TEST row (evals/datasets/category.jsonl) after normalisation, word order ignored;
  - removes duplicates; when the same text has two labels, the more trusted source wins (feedback > expense >
    synthetic), and a tie inside one source drops the text (it is ambiguous, not a training signal);
  - splits 90 / 10 into train and validation, stratified (each category keeps its share), with a fixed seed.
There is no test split here on purpose: the test set is the 211-row eval set, so every rung is compared on the same rows.
"""
from __future__ import annotations

import argparse
import random
import re
import sys
from collections import Counter, defaultdict

from app.core.categories import CATEGORIES, is_known_category, normalize_category

from training.category.common import (EXPORT_CSV, SEED, SYNTHETIC_CSV, TRAIN_CSV, VAL_CSV, bag_key, load_env,
                                      normalize, read_rows, test_keys, write_rows)

VAL_SHARE = 0.10
TRUST = {"feedback": 3, "expense": 2, "synthetic": 1}

_EMAILISH = re.compile(r"\S*@\S*")
_LONG_NUMBER = re.compile(r"\d[\d -]{4,}\d")         # 6+ characters of digits, spaces, dashes


def scrub(text: str) -> str:
    """Personal details out of an exported description: emails / UPI ids and long numbers removed."""
    return " ".join(_LONG_NUMBER.sub(" ", _EMAILISH.sub(" ", text or "")).split())


# ---------------------------------------------------------------- step 1: export
def export(email: str) -> int:
    from sqlalchemy import text as sql

    from app.database import get_sync_engine

    with get_sync_engine().connect() as conn:
        user_id = conn.execute(sql("SELECT id FROM users WHERE lower(email) = lower(:e)"), {"e": email}).scalar()
        if user_id is None:
            print(f"No user with email {email}.", file=sys.stderr)
            return 2
        expenses = conn.execute(sql(
            "SELECT description, category FROM expenses "
            "WHERE user_id = :u AND description IS NOT NULL AND description <> ''"), {"u": user_id}).all()
        feedback = conn.execute(sql(
            "SELECT text, final FROM category_feedback WHERE user_id = :u ORDER BY created_at"), {"u": user_id}).all()

    rows, skipped = [], Counter()
    for source, records in (("expense", expenses), ("feedback", feedback)):
        for text, category in records:
            if not is_known_category(category):
                skipped[f"{source}: category not one of the 7"] += 1
                continue
            clean = scrub(text)
            if len(normalize(clean)) < 2:
                skipped[f"{source}: empty after cleaning"] += 1
                continue
            rows.append({"text": clean, "label": normalize_category(category), "source": source})
    count = write_rows(EXPORT_CSV, rows)
    print(f"Exported {count} rows ({len(expenses)} expenses, {len(feedback)} corrections) to {EXPORT_CSV}")
    for reason, n in skipped.items():
        print(f"  skipped {n}: {reason}")
    return 0


# ---------------------------------------------------------------- step 2: build
def merge(rows: list[dict], forbidden: set[str]) -> tuple[list[dict], Counter]:
    """De-duplicated rows with no test-set text; the Counter says what was dropped and why."""
    dropped: Counter = Counter()
    by_key: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        key = bag_key(row["text"])
        if len(key) < 2:
            dropped["too short"] += 1
        elif key in forbidden:
            dropped["matches a test row"] += 1
        else:
            by_key[key].append(row)

    kept = []
    for group in by_key.values():
        best = max(TRUST.get(row["source"], 0) for row in group)
        top = [row for row in group if TRUST.get(row["source"], 0) == best]
        labels = {row["label"] for row in top}
        if len(labels) > 1:
            dropped["same text, conflicting labels"] += len(group)
            continue
        if len({row["label"] for row in group}) > 1:
            dropped["label overruled by a more trusted source"] += len(group) - len(top)
        dropped["duplicate"] += len(top) - 1
        kept.append(top[-1])                      # the latest row of the winning source
    return kept, dropped


def split(rows: list[dict], val_share: float = VAL_SHARE, seed: int = SEED) -> tuple[list[dict], list[dict]]:
    """Stratified: each category is shuffled with the seed and val_share of it (at least 1) goes to validation."""
    rng = random.Random(seed)
    train, val = [], []
    for label in CATEGORIES:
        group = sorted((row for row in rows if row["label"] == label), key=lambda row: normalize(row["text"]))
        rng.shuffle(group)
        n_val = max(1, round(len(group) * val_share)) if len(group) > 1 else 0
        val.extend(group[:n_val])
        train.extend(group[n_val:])
    return train, val


def build() -> int:
    if not SYNTHETIC_CSV.exists() and not EXPORT_CSV.exists():
        print(f"Nothing to build from: create {SYNTHETIC_CSV} (generate_synthetic) or {EXPORT_CSV} (--export).",
              file=sys.stderr)
        return 2
    rows = []
    if SYNTHETIC_CSV.exists():
        synthetic = read_rows(SYNTHETIC_CSV)
        rows += [{**row, "source": "synthetic"} for row in synthetic
                 if (row.get("keep") or "y").strip().lower() in ("y", "yes", "1", "true")]
        print(f"synthetic.csv: {len(synthetic)} rows, {len(rows)} with keep = y")
    if EXPORT_CSV.exists():
        exported = read_rows(EXPORT_CSV)
        rows += exported
        print(f"export.csv:    {len(exported)} rows")

    kept, dropped = merge(rows, test_keys())
    train, val = split(kept)
    write_rows(TRAIN_CSV, train)
    write_rows(VAL_CSV, val)

    print(f"\nKept {len(kept)} of {len(rows)} rows.")
    for reason, n in dropped.most_common():
        if n:
            print(f"  dropped {n}: {reason}")
    train_n, val_n = Counter(r["label"] for r in train), Counter(r["label"] for r in val)
    print(f"\n| Category | train | val |\n|---|---|---|")
    for label in CATEGORIES:
        print(f"| {label} | {train_n[label]} | {val_n[label]} |")
    print(f"| total | {len(train)} | {len(val)} |")
    smallest = min(train_n[label] for label in CATEGORIES)
    if smallest < 100:
        print(f"\nNote: the smallest category has {smallest} training rows; aim for 150+ per category.")
    print(f"\nWrote {TRAIN_CSV} and {VAL_CSV}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m training.category.prepare_data")
    parser.add_argument("--export", action="store_true", help="export your rows from the database, then stop")
    parser.add_argument("--email", help="with --export: your account's email")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    load_env()
    if args.export:
        if not args.email:
            parser.error("--export needs --email (only your own rows are exported)")
        return export(args.email)
    return build()


if __name__ == "__main__":
    raise SystemExit(main())

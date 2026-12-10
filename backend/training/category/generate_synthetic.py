"""Write candidate training rows with a larger Groq model, for you to REVIEW before training.

    cd backend
    python -m training.category.generate_synthetic                 # writes data/synthetic.csv (refuses to overwrite)
    python -m training.category.generate_synthetic --append        # adds new rows to an existing file
    python -m training.category.generate_synthetic --dry-run       # prints the plan and one prompt, calls nothing

For each category and each STYLE the model is asked for --per-call short descriptions, --rounds times; every round is told
what it already wrote, so it does not repeat itself. 7 categories x 5 styles x 2 rounds x 25 = up to 1,750 rows before
de-duplication. Needs GROQ_API_KEY.

Columns: text, label, source (always "synthetic"), style, keep. Review in a spreadsheet: fix a wrong label in place, set
keep to n for a row that is nonsense or that no Indian user would type. prepare_data.py uses only rows with keep = y.

The model knows the label guide (evals/suites/category_common.py LABEL_GUIDE), never the test set. Rows that happen to
match a test row are dropped later by prepare_data.py, not here, so this file shows what the model really wrote.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from app.core.categories import CATEGORIES
from app.llm.gateway import chat
from app.llm.json_utils import loads_lenient
from evals.suites.category_common import LABEL_GUIDE

from training.category.common import SYNTHETIC_CSV, load_env, normalize, read_rows, write_rows

FIELDS = ("text", "label", "source", "style", "keep")
DEFAULT_MODEL = "openai/gpt-oss-120b"
PROMPT_VERSION = "category_synth.v1"

STYLES: dict[str, str] = {
    "merchant": "mostly a shop, app, brand or service name, alone or with one or two words "
                "(Indian brands and local shops, e.g. 'Zepto atta', 'Rapido office')",
    "plain": "plain everyday English with no brand name, the way people note an expense in a hurry",
    "hinglish": "Hinglish: Hindi words in Latin script mixed with English, casual spelling (e.g. 'sabzi wala', 'doodh ka hisaab')",
    "devanagari": "Hindi in Devanagari script, sometimes with an English brand name inside",
    "tricky": "harder cases: no obvious keyword, a word that looks like another category, or close to a category border, "
              "but still clearly in this category by the guide",
}


def _system() -> str:
    guide = "\n".join(f"- {label}: {meaning}" for label, meaning in LABEL_GUIDE.items())
    return f"""You write realistic training data for an expense categoriser used by people in India.
Categories and what decides them:
{guide}

Reply with ONE JSON object and nothing else: {{"items": ["description", ...]}}"""


def _user(label: str, style: str, count: int, avoid: list[str]) -> str:
    seen = "\n".join(f"- {text}" for text in avoid[-80:]) or "- (none yet)"
    return f"""Write {count} different expense descriptions that belong to the category {label}.
Style: {STYLES[style]}.
Each is 1 to 6 words, as typed into an expense app; vary the items, brands, amounts of detail and wording.
No amounts, no dates, no people's names, no numbering. Every one must be {label} by the guide, not another category.
Do not repeat or lightly reword any of these:
{seen}"""


async def _ask(model: str, label: str, style: str, count: int, avoid: list[str]) -> list[str]:
    result = await chat(
        [{"role": "system", "content": _system()}, {"role": "user", "content": _user(label, style, count, avoid)}],
        model=model, temperature=0.9, max_tokens=3000, json_mode=True, timeout_s=60,
        node="category_synth", prompt_version=PROMPT_VERSION,
    )
    data, _ = loads_lenient(result.text)
    items = data.get("items") if isinstance(data, dict) else None
    return [" ".join(str(item).split()) for item in items or [] if isinstance(item, str) and item.strip()]


async def generate(model: str, per_call: int, rounds: int, pause_s: float, existing: list[dict]) -> list[dict]:
    seen = {normalize(row["text"]) for row in existing}
    new_rows: list[dict] = []
    calls = 0
    for label in CATEGORIES:
        for style in STYLES:
            written = [row["text"] for row in existing if row["label"] == label and row.get("style") == style]
            for round_no in range(1, rounds + 1):
                if calls and pause_s:
                    await asyncio.sleep(pause_s)
                calls += 1
                try:
                    items = await _ask(model, label, style, per_call, written)
                except Exception as exc:          # one failed call loses one batch, not the run
                    print(f"  {label:<13} {style:<10} round {round_no}: FAILED {type(exc).__name__}: {exc}")
                    continue
                added = 0
                for text in items:
                    key = normalize(text)
                    if key and key not in seen:
                        seen.add(key)
                        written.append(text)
                        new_rows.append({"text": text, "label": label, "source": "synthetic", "style": style,
                                         "keep": "y"})
                        added += 1
                print(f"  {label:<13} {style:<10} round {round_no}: {len(items)} written, {added} new")
    return new_rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m training.category.generate_synthetic")
    parser.add_argument("--model", default=os.getenv("CATEGORY_SYNTH_MODEL") or DEFAULT_MODEL)
    parser.add_argument("--per-call", type=int, default=25)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--pause", type=float, default=12.0,
                        help="seconds between calls (the free tier allows few tokens per minute on large models)")
    parser.add_argument("--append", action="store_true", help="add to an existing data/synthetic.csv")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")

    calls = len(CATEGORIES) * len(STYLES) * args.rounds
    print(f"{calls} calls to {args.model}, {args.per_call} rows each, {args.pause:.0f} s apart "
          f"(about {calls * args.pause / 60:.0f} min).")
    if args.dry_run:
        print("\n--- system ---\n" + _system() + "\n\n--- user (Food, hinglish) ---\n" + _user("Food", "hinglish", args.per_call, []))
        return 0
    if SYNTHETIC_CSV.exists() and not args.append:
        print(f"{SYNTHETIC_CSV} exists and may hold your review. Use --append to add rows, or move it away first.",
              file=sys.stderr)
        return 2
    load_env()
    if not os.getenv("GROQ_API_KEY", "").strip():
        print("GROQ_API_KEY is not set (backend/.env or the shell).", file=sys.stderr)
        return 2

    existing = read_rows(SYNTHETIC_CSV) if SYNTHETIC_CSV.exists() else []
    new_rows = asyncio.run(generate(args.model, args.per_call, args.rounds, args.pause, existing))
    total = write_rows(SYNTHETIC_CSV, [*existing, *new_rows], FIELDS)
    print(f"\n{len(new_rows)} new rows; {SYNTHETIC_CSV} now has {total}. Review it before running prepare_data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

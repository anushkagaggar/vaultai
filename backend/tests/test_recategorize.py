"""V8 scripts/recategorize.py: the dry-run report of how existing expenses would be categorised. No database needed:
the report logic is tested with fake models, and the script is checked to contain no write statement."""
from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from app.ml import category_model
from app.ml.category_model import Suggestion
from scripts import recategorize

pytestmark = pytest.mark.asyncio


def expense(i, description, category, amount=100.0):
    return {"id": i, "expense_date": "2026-12-01", "amount": amount, "description": description, "category": category}


ANSWERS = {
    "Zomato dinner": Suggestion("Food", 0.95, "finetuned", False),
    "uber home": Suggestion("Food", 0.31, "finetuned", True),
    "bijli ka bill": Suggestion("Utilities", 0.88, "finetuned", False),
    "cult fit": Suggestion("Health", 0.7, "finetuned", False),
}


async def fake_predict(texts):
    return [ANSWERS.get(t) for t in texts]


async def test_every_verdict():
    rows = await recategorize.build_report([
        expense(1, "Zomato dinner", "food"),             # stored lower-case, as the API stores it
        expense(2, "uber home", "Transport"),
        expense(3, " bijli  ka bill ", "Other", 900),     # whitespace tidied before asking
        expense(4, "cult fit", "fitness", 500),          # free-text category from before the 7
        expense(5, None, "Food"),
        expense(6, "", "Food"),
        expense(7, "unknown thing", "Food"),             # the model failed on this row
    ], fake_predict)

    assert [(r.id, r.verdict, r.suggested) for r in rows] == [
        (1, "same", "Food"), (2, "unsure", "Food"), (3, "change", "Utilities"), (4, "not_in_7", "Health"),
        (5, "no_text", ""), (6, "no_text", ""), (7, "error", ""),
    ]


async def test_the_summary_has_counts_and_amounts_but_never_descriptions():
    rows = await recategorize.build_report([expense(3, "bijli ka bill", "Other", 900),
                                            expense(8, "bijli ka bill", "Other", 100),
                                            expense(4, "cult fit", "fitness", 500)], fake_predict)

    text = recategorize.summary(rows)

    assert "change 2" in text and "not_in_7 1" in text
    assert re.search(r"Other\s+Utilities\s+change\s+2\s+1,000.00", text)
    assert "bijli" not in text and "cult" not in text


async def test_the_csv_round_trips(tmp_path):
    rows = await recategorize.build_report([expense(1, "बिजली बिल", "Utilities")],
                                           lambda texts: _const(texts, Suggestion("Utilities", 0.9, "finetuned", False)))
    path = tmp_path / "private" / "report.csv"

    recategorize.write_report(rows, path)

    with path.open(encoding="utf-8-sig") as handle:
        assert list(csv.DictReader(handle)) == [{"id": "1", "expense_date": "2026-12-01", "amount": "100.0",
                                                 "description": "बिजली बिल", "stored": "Utilities",
                                                 "suggested": "Utilities", "confidence": "0.9", "verdict": "same"}]


async def _const(texts, suggestion):
    return [suggestion for _ in texts]


async def test_a_local_model_predicts_in_batches_with_the_review_threshold(monkeypatch):
    calls = []

    class FakeLocal:
        def predict(self, texts):
            calls.append(len(texts))
            return [("Food", 0.4 if t.endswith("?") else 0.9) for t in texts]

    monkeypatch.setattr(category_model, "local_model", lambda name: FakeLocal())
    monkeypatch.setenv("CATEGORY_REVIEW_THRESHOLD", "0.5")
    predict = recategorize.predictor("finetuned")

    out = await predict([f"row {i}" for i in range(100)] + ["sure?"])

    assert calls == [64, 37]
    assert out[0] == Suggestion("Food", 0.9, "finetuned", False) and out[-1].needs_review


async def test_an_llm_failure_marks_only_that_row(monkeypatch):
    async def ask(name, text):
        if text == "bad":
            raise RuntimeError("timeout")
        return Suggestion("Food", None, "llm", False)

    monkeypatch.setattr(category_model, "ask", ask)

    out = await recategorize.predictor("llm")(["good", "bad", "good"])

    assert [s and s.category for s in out] == ["Food", None, "Food"]


async def test_ask_uses_exactly_one_model(monkeypatch):
    monkeypatch.setattr(category_model.category_rules, "classify", lambda text: ("Transport", "uber"))

    assert await category_model.ask("keyword", "  uber   home ") == Suggestion("Transport", None, "keyword", False)
    with pytest.raises(ValueError):
        await category_model.ask("gpt", "x")


def test_the_script_never_writes():
    source = Path(recategorize.__file__).read_text(encoding="utf-8")
    sql = " ".join(re.findall(r'"([^"]*)"', source)).upper()

    assert "SET TRANSACTION READ ONLY" in sql
    for verb in ("INSERT ", "UPDATE ", "DELETE ", "ALTER ", "DROP ", "TRUNCATE ", "COMMIT"):
        assert verb not in sql, verb


def test_the_report_goes_to_the_git_ignored_folder():
    root = Path(recategorize.__file__).resolve().parents[2]
    ignored = (root / ".gitignore").read_text(encoding="utf-8")
    assert "backend/training/category/data/private/" in ignored
    assert recategorize.REPORT_CSV.parent == root / "backend" / "training" / "category" / "data" / "private"

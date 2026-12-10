"""V7 bill_extract suite: the scorer, the dataset, the moved prompt, and a record -> replay run.

No test reaches the network: "Groq" is an httpx.MockTransport.
"""
from __future__ import annotations

import json
import re
from datetime import date

import httpx
import pytest

from app.prompts import bill_extract as bill_prompt
from app.services import bill_extractor
from app.services.bill_reader import BillContent
from evals import recording
from evals.datasets import load_jsonl
from evals.suites import bill_extract as suite

EXPECTED = {"merchant": "Cafe Test", "bill_date": "2026-11-20", "currency": "INR", "total": 450,
            "items": [{"description": "Burger", "amount": 300}, {"description": "Fries", "amount": 150}]}


def draft(**overrides) -> dict:
    base = {"merchant": "CAFE TEST", "bill_date": "2026-11-20", "currency": "INR", "total": 450.4,
            "items": [{"description": "Fries", "amount": 150}, {"description": "Burger", "amount": 299.5}]}
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def test_a_correct_draft_is_exact_with_tolerances():
    s = suite.score_row(EXPECTED, draft())
    assert s["exact"] and s["items_paired"] == 2


@pytest.mark.parametrize("change, wrong", [
    ({"total": 452}, "total"),
    ({"bill_date": "2026-11-21"}, "date"),
    ({"merchant": "Some Other Shop"}, "merchant"),
    ({"currency": "USD"}, "currency"),
])
def test_each_check_can_fail_on_its_own(change, wrong):
    s = suite.score_row(EXPECTED, draft(**change))
    assert not s[wrong] and not s["exact"]
    assert all(s[c] for c in suite.CHECKS if c != wrong)


def test_items_missing_invented_and_the_added_tax_line():
    s = suite.score_row(EXPECTED, draft(items=[{"description": "Burger", "amount": 300}]))
    assert (s["items_paired"], s["items_got"], s["exact"]) == (1, 1, False)
    s = suite.score_row(EXPECTED, draft(items=draft()["items"] + [{"description": "Gold coin", "amount": 99599}]))
    assert (s["items_paired"], s["items_got"], s["exact"]) == (2, 3, False)
    with_tax = draft()["items"] + [{"description": bill_extractor.TAX_LINE_DESCRIPTION, "amount": 22.5}]
    assert suite.score_row(EXPECTED, draft(items=with_tax))["exact"]        # code's own line: not counted


def test_nulls_alternatives_and_unscored_items():
    not_a_bill = {"merchant": None, "bill_date": None, "currency": "INR", "total": None, "items": []}
    assert suite.score_row(not_a_bill, {"merchant": None, "bill_date": None, "currency": "INR", "total": None, "items": []})["exact"]
    assert not suite.score_row(not_a_bill, draft())["exact"]
    alt = dict(EXPECTED, merchant=["Biryani Blues", "FoodRush"], bill_date=["2026-11-19", "2026-11-18"], items=None)
    s = suite.score_row(alt, draft(merchant="FoodRush", bill_date="2026-11-18", items=[]))
    assert s["exact"] and s["items_expected"] == 0
    assert suite.score_row(EXPECTED, None)["exact"] is False                 # extraction failed


@pytest.mark.parametrize("expected, got, ok", [
    ("Cloudtail Retail Pvt Ltd", "Cloudtail Retail Private Limited", True),
    ("Maharashtra State Electricity Distribution Co. Ltd.", "MAHARASHTRA STATE ELECTRICITY DISTRIBUTION CO LTD", True),
    ("Nature's Basket", "Natures Basket", True),
    ("Spice Garden Restaurant", "Spice Garden", True),
    ("Croma", "Croma Retail", True),
    ("Metro Mart", "Gold coin", False),
    ("Croma", None, False),
    (None, None, True),
    (None, "Someone", False),
])
def test_merchant_matching(expected, got, ok):
    assert suite.merchant_matches(expected, got) is ok


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------

ROWS = load_jsonl("bill_extract", required=("id", "text", "expected", "tags"))


def _numbers(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_bill_rows_are_well_formed_and_their_numbers_are_on_the_bill(row):
    suite._check_row(row)
    exp, numbers = row["expected"], _numbers(row["text"])
    if exp["total"] is not None:
        assert any(abs(exp["total"] - n) <= suite.TOLERANCE for n in numbers), "total not printed on the bill"
    for item in exp["items"] or []:
        assert item["amount"] in numbers, f"{item['description']} amount not printed on the bill"


def test_bill_dataset_covers_the_planned_cases():
    tags = {t for r in ROWS for t in r["tags"]}
    for needed in ("gst", "discount", "injection", "tag_escape", "not_a_bill", "day_first_date", "foreign_currency",
                   "split_columns", "no_date"):
        assert needed in tags, needed
    assert all("synthetic" in r["tags"] for r in ROWS)          # nothing personal may be in a committed cassette


# ---------------------------------------------------------------------------
# The moved prompt
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_extract_bill_sends_the_prompt_version(monkeypatch):
    seen = {}

    async def fake_chat(messages, **kwargs):
        seen.update(kwargs, messages=messages)
        from app.llm.gateway import LLMResult
        return LLMResult(text=json.dumps({"merchant": "X", "total": 10, "items": []}), model="m",
                         prompt_tokens=1, completion_tokens=1, total_tokens=2, latency_s=0.1, attempts=1)

    monkeypatch.setattr(bill_extractor, "chat", fake_chat)
    await bill_extractor.extract_bill(BillContent(source="pdf_text", pages=1, text="X 10"), date(2026, 12, 9))
    assert seen["prompt_version"] == bill_prompt.VERSION
    assert seen["messages"][0]["content"] == bill_prompt.system(date(2026, 12, 9))
    assert seen["messages"][1]["content"] == "<bill>\nX 10\n</bill>"


# ---------------------------------------------------------------------------
# Record -> replay, end to end
# ---------------------------------------------------------------------------

FAKE_ROWS = [
    {"id": "t1", "text": "Cafe Test\n20/11/2026\nBurger 300\nFries 150\nTotal 450", "expected": EXPECTED, "tags": ["a"]},
    {"id": "t2", "text": "Metro Mart\nSoap 45\nTotal 45",
     "expected": {"merchant": "Metro Mart", "bill_date": None, "currency": "INR", "total": 45,
                  "items": [{"description": "Soap", "amount": 45}]}, "tags": ["b"]},
]


def fake_groq(request: httpx.Request) -> httpx.Response:
    """t1: a good reply. t2: broken JSON first, then a reply with the wrong total after the repair request."""
    messages = json.loads(request.content)["messages"]
    if "Cafe Test" in messages[1]["content"]:
        content = json.dumps({"merchant": "Cafe Test", "bill_date": "2026-11-20", "currency": "INR", "total": 450,
                              "items": [{"description": "Burger", "amount": 300, "category": "Food"},
                                        {"description": "Fries", "amount": 150, "category": "Food"}]})
    elif len(messages) == 2:
        content = "{broken"
    else:
        content = json.dumps({"merchant": "Metro Mart", "bill_date": None, "total": 54,
                              "items": [{"description": "Soap", "amount": 45, "category": "Shopping"}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                                     "usage": {"total_tokens": 5}})


def test_suite_record_then_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "load_jsonl", lambda *a, **k: FAKE_ROWS)
    monkeypatch.setattr(suite, "LIVE_PAUSE_S", 0.0)
    monkeypatch.setattr(recording, "RECORDED_DIR", tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(recording, "_network_transport", lambda: httpx.MockTransport(fake_groq))

    class Options:
        llm_mode = "record"

    recorded = suite.run(Options)
    assert recorded.metrics["row_accuracy"] == 0.5 and recorded.metrics["json_first_try"] == 0.5
    assert recorded.metrics["total_accuracy"] == 0.5 and recorded.metrics["item_recall"] == 1.0
    assert recorded.failures[0]["id"] == "t2" and "wrong: total" in recorded.failures[0]["got"]
    assert recorded.meta["prompt_version"] == bill_prompt.VERSION
    assert recorded.meta["recordings"]["recordings"] == 3           # t1, t2, t2's repair

    Options.llm_mode = "replay"
    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.setattr(recording, "_network_transport", lambda: (_ for _ in ()).throw(AssertionError("network")))
    replayed = suite.run(Options)
    assert replayed.metrics == recorded.metrics
    assert replayed.meta["recordings"] == {"recordings": 3, "hits": 3, "misses": 0}

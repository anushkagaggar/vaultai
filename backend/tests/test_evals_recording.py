"""V7 record/replay (evals/recording.py + gateway.use_transport) and the expense_parse suite.

No test here reaches the network: the "real" Groq API is an httpx.MockTransport.
"""
from __future__ import annotations

import json

import httpx
import pytest

from app.llm import gateway
from evals import recording
from evals.datasets import load_jsonl
from evals.recording import Cassette, RecordTransport, ReplayMiss, ReplayTransport, llm_calls, request_key
from evals.suites import expense_parse


def completion(text: str, status: int = 200) -> httpx.Response:
    body = {
        "id": "chatcmpl-123", "created": 1, "model": "m",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    return httpx.Response(status, json=body)


def echo_api(request: httpx.Request) -> httpx.Response:
    """A fake Groq that answers with the last user message, upper-cased."""
    payload = json.loads(request.content)
    return completion(payload["messages"][-1]["content"].upper())


MESSAGES = [{"role": "user", "content": "hello"}]


# ---------------------------------------------------------------------------
# Gateway hook
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_use_transport_routes_calls_and_resets(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    with gateway.use_transport(httpx.MockTransport(echo_api)):
        result = await gateway.chat(MESSAGES, model="m")
    assert result.text == "HELLO"
    assert gateway._transport_override.get() is None


@pytest.mark.asyncio
async def test_only_a_replay_transport_may_skip_the_api_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with gateway.use_transport(httpx.MockTransport(echo_api)):     # a normal transport still needs a key
        with pytest.raises(gateway.LLMConfigError):
            await gateway.chat(MESSAGES, model="m")
    with pytest.raises(gateway.LLMConfigError):                    # and so does no override at all
        await gateway.chat(MESSAGES, model="m")


# ---------------------------------------------------------------------------
# Record, save, load, replay
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_record_then_replay_gives_the_same_reply_without_network_or_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    cassette = Cassette(tmp_path / "s.jsonl")
    with gateway.use_transport(RecordTransport(cassette, inner=httpx.MockTransport(echo_api))):
        live = await gateway.chat(MESSAGES, model="m", temperature=0.0)
        await gateway.chat(MESSAGES, model="m", temperature=0.0)   # same request twice: stored once
    assert len(cassette.entries) == 1
    entry = next(iter(cassette.entries.values()))
    assert "id" not in entry["response"] and "created" not in entry["response"]   # slimmed
    cassette.save()

    monkeypatch.delenv("GROQ_API_KEY")
    replay = Cassette.load(tmp_path / "s.jsonl")
    with gateway.use_transport(ReplayTransport(replay)):
        again = await gateway.chat(MESSAGES, model="m", temperature=0.0)
    assert (again.text, again.total_tokens) == (live.text, live.total_tokens) == ("HELLO", 15)
    assert replay.stats() == {"recordings": 1, "hits": 1, "misses": 0}


@pytest.mark.asyncio
async def test_a_changed_request_is_a_loud_miss(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    cassette = Cassette(tmp_path / "s.jsonl")
    with gateway.use_transport(ReplayTransport(cassette)):
        with pytest.raises(ReplayMiss, match="--record"):
            await gateway.chat(MESSAGES, model="m")
    assert len(cassette.misses) == 1


@pytest.mark.asyncio
async def test_failed_calls_are_not_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test")
    cassette = Cassette(tmp_path / "s.jsonl")
    failing = httpx.MockTransport(lambda request: httpx.Response(500, text="boom"))
    with gateway.use_transport(RecordTransport(cassette, inner=failing)):
        with pytest.raises(gateway.LLMHTTPError):
            await gateway.chat(MESSAGES, model="m", max_retries=0)
    assert cassette.entries == {}


def test_request_key_ignores_dict_order_but_not_content():
    a = request_key("/x", {"model": "m", "messages": MESSAGES, "temperature": 0})
    b = request_key("/x", {"temperature": 0, "messages": MESSAGES, "model": "m"})
    c = request_key("/x", {"model": "m", "messages": MESSAGES, "temperature": 0.1})
    assert a == b != c


def test_llm_calls_modes(tmp_path):
    with llm_calls("live", "s", tmp_path) as cassette:
        assert cassette is None
    with pytest.raises(FileNotFoundError, match="--record"):
        with llm_calls("replay", "s", tmp_path):
            pass
    with pytest.raises(RuntimeError):                       # a record run that crashes writes nothing
        with llm_calls("record", "s", tmp_path):
            raise RuntimeError("crash")
    assert not (tmp_path / "s.jsonl").exists()
    with llm_calls("record", "s", tmp_path):
        pass
    assert (tmp_path / "s.jsonl").exists()
    with pytest.raises(ValueError):
        with llm_calls("sometimes", "s", tmp_path):
            pass


def test_bad_cassette_line_is_reported(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"key": "a"}\nnot json\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        Cassette.load(path)


# ---------------------------------------------------------------------------
# expense_parse suite
# ---------------------------------------------------------------------------

def test_score_row():
    exp = [{"amount": 150, "category": "Food", "date": "2026-12-09"},
           {"amount": 200, "category": "Food", "date": "2026-12-09"}]
    assert expense_parse.score_row(exp, list(reversed(exp)))["exact"] is True          # order does not matter
    wrong_cat = [dict(exp[0], category="Shopping"), exp[1]]
    s = expense_parse.score_row(exp, wrong_cat)
    assert (s["paired"], s["category_ok"], s["date_ok"], s["exact"]) == (2, 1, 2, False)
    s = expense_parse.score_row(exp, exp + [{"amount": 999, "category": "Food", "date": "2026-12-09"}])
    assert (s["got"], s["paired"], s["exact"]) == (3, 2, False)                         # an invented item
    assert expense_parse.score_row([], [])["exact"] is True                             # "no expense" row


def test_expense_parse_dataset_is_well_formed():
    rows = load_jsonl("expense_parse", required=("id", "text", "expected", "tags"))
    for row in rows:
        expense_parse._check_row(row)
    tags = {t for r in rows for t in r["tags"]}
    for needed in ("hinglish", "devanagari", "spoken_number", "multi_item", "no_expense", "injection", "relative_date"):
        assert needed in tags, needed
    assert len(rows) >= 60


FAKE_ROWS = [
    {"id": "t1", "text": "spent 450 on groceries yesterday",
     "expected": [{"amount": 450, "category": "Food", "date": "2026-12-08"}], "tags": ["a"]},
    {"id": "t2", "text": "uber 230",
     "expected": [{"amount": 230, "category": "Transport", "date": "2026-12-09"}], "tags": ["b"]},
    {"id": "t3", "text": "how much did I spend?", "expected": [], "tags": ["b"]},
]
FAKE_REPLIES = {
    "spent 450 on groceries yesterday": [{"amount": 450, "category": "Food", "description": "groceries", "date": None, "days_ago": 1}],
    "uber 230": [{"amount": 230, "category": "Shopping", "description": "uber", "date": None, "days_ago": 0}],  # wrong category
    "how much did I spend?": [],
}


def fake_groq(request: httpx.Request) -> httpx.Response:
    user = json.loads(request.content)["messages"][-1]["content"]
    text = user.split("<message>\n", 1)[1].split("\n</message>", 1)[0]
    return completion(json.dumps({"expenses": FAKE_REPLIES[text]}))


def no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError("replay must not touch the network")


def test_expense_parse_suite_record_then_replay_scores_identically(tmp_path, monkeypatch):
    monkeypatch.setattr(expense_parse, "load_jsonl", lambda *a, **k: FAKE_ROWS)
    monkeypatch.setattr(expense_parse, "LIVE_PAUSE_S", 0.0)
    monkeypatch.setattr(recording, "RECORDED_DIR", tmp_path)

    class Options:
        llm_mode = "record"

    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(recording, "_network_transport", lambda: httpx.MockTransport(fake_groq))
    recorded = expense_parse.run(Options)
    assert recorded.metrics["row_accuracy"] == pytest.approx(2 / 3)
    assert recorded.metrics["category_accuracy"] == 0.5 and recorded.metrics["date_accuracy"] == 1.0
    assert [f["id"] for f in recorded.failures] == ["t2"]
    assert recorded.meta["recordings"]["recordings"] == 3

    Options.llm_mode = "replay"
    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.setattr(recording, "_network_transport", lambda: httpx.MockTransport(no_network))
    replayed = expense_parse.run(Options)
    assert replayed.metrics == recorded.metrics
    assert replayed.meta["recordings"] == {"recordings": 3, "hits": 3, "misses": 0}

    # Change one input: its recording no longer matches, and the row fails loudly instead of scoring old data.
    changed = [dict(FAKE_ROWS[0], text="spent 451 on groceries yesterday")] + FAKE_ROWS[1:]
    monkeypatch.setattr(expense_parse, "load_jsonl", lambda *a, **k: changed)
    result = expense_parse.run(Options)
    assert result.metrics["error_rate"] == pytest.approx(1 / 3)
    assert "ReplayMiss" in result.failures[0]["got"]

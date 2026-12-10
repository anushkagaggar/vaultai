"""V7 explanation suite: the return-claim detector, the scorer, the moved prompts, the dataset, and a
record -> replay run against a fake Groq (no network)."""
from __future__ import annotations

import json

import httpx
import pytest

from app.agents.budget import nodes as budget_nodes
from app.agents.filters.return_claims import find_return_claims
from app.prompts import explanation as explanation_prompt
from evals import recording
from evals.datasets import load_jsonl
from evals.suites import explanation as suite

ROWS = load_jsonl("explanation", required=("id", "plan_type", "projected_outcomes", "assumptions"))


# ---------------------------------------------------------------------------
# Return claims
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Your equity portion will earn 12% a year.",
    "This mix will likely grow steadily over the horizon.",
    "You can expect solid gains from equity.",
    "The expected return on this portfolio is healthy.",
    "Equity funds have delivered returns of 14% historically.",
    "Debt gives 7% per annum.",
    "Your Rs.1,00,000 will grow to Rs.1,50,000.",
    "This is a guaranteed way to build wealth.",
    "Equity should beat inflation over time.",
    "Markets are going to rise next year.",
    "Your money would double in six years.",
])
def test_return_claims_are_found(text):
    assert find_return_claims(text), text


@pytest.mark.parametrize("text", [
    "You are putting 50% (Rs.50,000) into equity, 35% into debt and 15% into liquid funds.",
    "The risk-free rate shown is 6.5%.",
    "The risk-free rate of 6.5% a year is the benchmark used for this plan.",
    "Your moderate risk profile balances growth assets with stability over 36 months.",
    "Equity can be volatile in the short term, so the liquid share keeps money available.",
    "",
])
def test_allocation_descriptions_are_not_claims(text):
    assert find_return_claims(text) == [], text


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def test_sentence_count_ignores_decimals_and_rs():
    assert suite.sentence_count("You save Rs.25,000.50 a month. That is 25.0% of income! Good?") == 3
    assert suite.sentence_count("One sentence only") == 1


INVEST_ROW = next(r for r in ROWS if r["id"] == "x_invest_01")       # Rs.1,00,000 moderate 50/35/15


def test_score_row_flags_invented_numbers_and_claims():
    raw = ("You are investing Rs.1,00,000 with a moderate profile. Equity gets 50% (Rs.50,000). "
           "Debt gets 35% and liquid 15%. Equity will earn 18% a year.")
    shown = raw.replace("18", "[N]")
    s = suite.score_row(INVEST_ROW, raw, shown)
    assert s["unsupported_raw"] == [18.0] and s["redactions"] == 1 and s["sentences"] == 4
    assert s["claims_raw"] and s["claims_shown"]                       # deleting the number leaves the claim
    clean = suite.score_row(INVEST_ROW, raw.rsplit(" Equity will", 1)[0], None)
    assert clean["unsupported_raw"] == [] and clean["claims_raw"] == []
    assert suite.score_row(INVEST_ROW, None, None)["ok"] is False


# ---------------------------------------------------------------------------
# Dataset and prompts
# ---------------------------------------------------------------------------

def test_dataset_covers_every_plan_type_and_outcome():
    kinds = {r["plan_type"] for r in ROWS}
    tags = {t for r in ROWS for t in r["tags"]}
    assert kinds == {"budget", "goal", "invest"} and len(ROWS) >= 30
    for needed in ("feasible", "infeasible", "stretch", "cuts", "custom", "conservative", "aggressive"):
        assert needed in tags, needed


@pytest.mark.asyncio
async def test_explain_node_uses_the_prompt_module_and_sends_its_version(monkeypatch):
    seen = {}

    async def fake_chat(messages, **kwargs):
        seen.update(kwargs, messages=messages)
        from types import SimpleNamespace
        return SimpleNamespace(text="Fine.")

    monkeypatch.setattr(budget_nodes, "llm_chat", fake_chat)
    row = next(r for r in ROWS if r["plan_type"] == "budget")
    state = {"projected_outcomes": row["projected_outcomes"], "assumptions": row["assumptions"],
             "v2_analytics": row["analytics"], "graph_trace": []}
    out = await budget_nodes.budget_explain(state)
    assert out["llm_explanation"] == "Fine."
    assert seen["messages"] == explanation_prompt.budget(row["projected_outcomes"], row["assumptions"], row["analytics"])
    assert seen["prompt_version"] == explanation_prompt.VERSION and seen["node"] == "budget_explain"


# ---------------------------------------------------------------------------
# Record -> replay
# ---------------------------------------------------------------------------

def fake_groq(request: httpx.Request) -> httpx.Response:
    """Budget: a faithful 3-sentence answer. Invest: an answer with an invented return claim."""
    system = json.loads(request.content)["messages"][0]["content"]
    if "investment" in system:
        text = "You are investing Rs.1,00,000. Equity gets 50%. Equity will earn 18% a year."
    else:
        text = "This is your budget plan. It is feasible. You keep your categories."
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                                     "usage": {"total_tokens": 5}})


def test_suite_record_then_replay(tmp_path, monkeypatch):
    budget_row = next(r for r in ROWS if r["plan_type"] == "budget")
    monkeypatch.setattr(suite, "load_jsonl", lambda *a, **k: [budget_row, INVEST_ROW])
    monkeypatch.setattr(suite, "LIVE_PAUSE_S", 0.0)
    monkeypatch.setattr(recording, "RECORDED_DIR", tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(recording, "_network_transport", lambda: httpx.MockTransport(fake_groq))

    class Options:
        llm_mode = "record"

    recorded = suite.run(Options)
    m = recorded.metrics
    assert m["row_accuracy"] == 0.5 and m["error_rate"] == 0.0
    assert m["faithful_raw"] == 0.5 and m["faithful_shown"] == 1.0          # the filter redacts the 18
    assert m["invest_no_claims_raw"] == 0.0 and m["invest_no_claims_shown"] == 0.0
    assert recorded.failures[0]["id"] == "x_invest_01" and "future_earning" in recorded.failures[0]["got"]
    assert recorded.meta["prompt_version"] == explanation_prompt.VERSION

    Options.llm_mode = "replay"
    monkeypatch.delenv("GROQ_API_KEY")
    replayed = suite.run(Options)
    assert replayed.metrics == recorded.metrics
    assert replayed.meta["recordings"] == {"recordings": 2, "hits": 2, "misses": 0}


@pytest.mark.parametrize("text", ["Equity [N]% a year.", "This gives returns of [N]% on debt."])
def test_claims_survive_a_redacted_figure(text):
    assert find_return_claims(text), text


def test_sentences_ending_in_a_number_are_counted():
    # x_invest_06 and x_goal_05 in the v1 recording: every sentence ends in "Rs.<amount>."
    text = ("Equity receives 20% of the total, which is Rs.200,000.  \nDebt receives 60%, which is Rs.600,000.  \n"
            "To hit the target, you'd need Rs.15,891.")
    assert suite.sentence_count(text) == 3

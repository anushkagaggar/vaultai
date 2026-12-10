"""Build datasets/explanation.jsonl: synthetic plans made by the REAL deterministic nodes.

    cd backend
    python -m evals.make_explanation_dataset

Each case below is a plan request (and, for budget, the spending history the analytics would give).
The script runs budget_optimize / goal_simulate / invest_allocate on it, exactly as the plan graph
does, and saves the resulting projected_outcomes and assumptions as a fixed snapshot. The suite then
only has to call the LLM: if the deterministic code changes later, the snapshot (and so the recorded
prompts) stays the same until this script is run again on purpose.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.agents.budget.nodes import budget_optimize
from app.agents.goal.nodes import goal_simulate
from app.agents.invest.nodes import invest_allocate

OUT = Path(__file__).resolve().parent / "datasets" / "explanation.jsonl"


def _cats(**monthly) -> list[dict]:
    """Category spend per MONTH -> the 90-day totals V2 analytics reports."""
    return [{"category": name, "total": round(amount * 3, 2)} for name, amount in monthly.items()]


def _analytics(trend: str, **monthly) -> dict:
    total = sum(monthly.values())
    return {
        "rolling": {"30_day_avg": total, "60_day_avg": total, "90_day_avg": total * 3},
        "monthly": {"current_month": total, "previous_month": total, "percent_change": 0.0},
        "trend_type": trend,
        "categories": _cats(**monthly),
    }


BUDGET = [
    ("x_budget_01", {"income_monthly": 60000}, _analytics("stable", rent=18000, food=9000, transport=3000, shopping=4000), []),
    ("x_budget_02", {"income_monthly": 45000, "savings_target_pct": 0.30}, _analytics("moderate_increase", rent=15000, food=8000, shopping=6000, entertainment=3000), []),
    ("x_budget_03", {"income_monthly": 120000, "savings_target_pct": 0.25}, _analytics("stable", rent=35000, food=15000, transport=6000, utilities=4000, shopping=10000), ["high_income"]),
    ("x_budget_04", {"income_monthly": 30000, "fixed_categories": ["rent"]}, _analytics("spike", rent=14000, food=7000, transport=2500, shopping=3500), ["fixed_category"]),
    ("x_budget_05", {"income_monthly": 25000, "fixed_categories": ["rent", "utilities"]}, _analytics("spike", rent=18000, utilities=4000, food=6000), ["fixed_category"]),
    ("x_budget_06", {"income_monthly": 80000, "savings_target_pct": 0.10}, _analytics("drop", rent=22000, food=10000, health=3000), ["low_target"]),
    ("x_budget_07", {"income_monthly": 55000, "savings_target_pct": 0.40}, _analytics("volatile", rent=12000, food=9000, transport=4000, entertainment=5000, shopping=5000), ["high_target"]),
    ("x_budget_08", {"income_monthly": 200000, "savings_target_pct": 0.35}, _analytics("stable", rent=60000, food=20000, transport=10000, health=5000, shopping=25000, entertainment=8000), ["high_income", "many_categories"]),
    ("x_budget_09", {"income_monthly": 40000}, _analytics("insufficient_data"), ["no_categories"]),
    ("x_budget_10", {"income_monthly": 70000, "savings_target_pct": 0.20, "fixed_categories": ["rent", "health"]}, _analytics("moderate_increase", rent=25000, health=6000, food=12000, shopping=9000, entertainment=4000), ["fixed_category"]),
]

GOAL = [
    ("x_goal_01", {"goal_type": "emergency_fund", "target_amount": 300000, "horizon_months": 12, "current_savings": 50000, "monthly_savings": 25000}, []),
    ("x_goal_02", {"goal_type": "purchase", "target_amount": 800000, "horizon_months": 24, "current_savings": 100000, "monthly_savings": 12000}, []),
    ("x_goal_03", {"goal_type": "travel", "target_amount": 150000, "horizon_months": 10, "current_savings": 20000, "monthly_savings": 11000}, []),
    ("x_goal_04", {"goal_type": "education", "target_amount": 2500000, "horizon_months": 60, "current_savings": 300000, "monthly_savings": 30000}, ["long_horizon"]),
    ("x_goal_05", {"goal_type": "retirement", "target_amount": 10000000, "horizon_months": 240, "current_savings": 500000, "monthly_savings": 15000}, ["long_horizon", "large_numbers"]),
    ("x_goal_06", {"goal_type": "savings", "target_amount": 50000, "horizon_months": 6, "current_savings": 45000, "monthly_savings": 5000}, ["almost_there"]),
    ("x_goal_07", {"goal_type": "purchase", "target_amount": 1200000, "horizon_months": 36, "current_savings": 0, "monthly_savings": 15000}, ["no_savings"]),
    ("x_goal_08", {"goal_type": "emergency_fund", "target_amount": 180000, "horizon_months": 18, "current_savings": 30000, "monthly_savings": 8500}, []),
    ("x_goal_09", {"goal_type": "savings", "target_amount": 100000, "horizon_months": 12, "current_savings": 120000, "monthly_savings": 2000}, ["already_reached"]),
    ("x_goal_10", {"goal_type": "debt_payoff", "target_amount": 200000, "outstanding": 200000, "interest_rate": 14.0, "monthly_payment": 10000, "horizon_months": 24}, ["debt"]),
]

INVEST = [
    ("x_invest_01", {"investment_amount": 100000, "risk_profile": "moderate", "horizon_months": 36}, ["moderate"]),
    ("x_invest_02", {"investment_amount": 500000, "risk_profile": "aggressive", "horizon_months": 120}, ["aggressive", "long_horizon"]),
    ("x_invest_03", {"investment_amount": 50000, "risk_profile": "conservative", "horizon_months": 12}, ["conservative", "short_horizon"]),
    ("x_invest_04", {"investment_amount": 2500000, "risk_profile": "aggressive", "horizon_months": 60}, ["aggressive", "large_numbers"]),
    ("x_invest_05", {"investment_amount": 25000, "risk_profile": "moderate", "horizon_months": 6}, ["moderate", "short_horizon"]),
    ("x_invest_06", {"investment_amount": 1000000, "risk_profile": "conservative", "horizon_months": 240}, ["conservative", "long_horizon"]),
    ("x_invest_07", {"investment_amount": 300000, "risk_profile": "custom", "custom_equity_pct": 40, "custom_debt_pct": 40, "custom_liquid_pct": 20, "horizon_months": 48}, ["custom"]),
    ("x_invest_08", {"investment_amount": 750000, "risk_profile": "custom", "custom_equity_pct": 90, "custom_debt_pct": 5, "custom_liquid_pct": 5, "horizon_months": 180}, ["custom", "equity_heavy"]),
    ("x_invest_09", {"investment_amount": 120000, "risk_profile": "moderate", "horizon_months": 24}, ["moderate"]),
    ("x_invest_10", {"investment_amount": 5000000, "risk_profile": "moderate", "horizon_months": 84}, ["moderate", "large_numbers"]),
    ("x_invest_11", {"investment_amount": 60000, "risk_profile": "aggressive", "horizon_months": 12}, ["aggressive", "short_horizon"]),
    ("x_invest_12", {"investment_amount": 200000, "risk_profile": "custom", "custom_equity_pct": 0, "custom_debt_pct": 70, "custom_liquid_pct": 30, "horizon_months": 36}, ["custom", "no_equity"]),
]


def _snapshot(node, request_params: dict, analytics: dict) -> dict:
    state = {"request_params": request_params, "v2_analytics": analytics, "graph_trace": [],
             "external_data": {"risk_free_rate_pct": 6.5, "inflation_pct": 5.5}}
    out = node(state)
    return {"projected_outcomes": out["projected_outcomes"], "assumptions": out["assumptions"]}


def build() -> list[dict]:
    rows = []
    for rid, params, analytics, tags in BUDGET:
        snap = _snapshot(budget_optimize, params, analytics)
        alloc = snap["projected_outcomes"]["budget_allocation"]
        outcome = [alloc["status"].lower()] + (["cuts"] if any(a.get("cut_amount", 0) > 0 for a in alloc.get("allocations", [])) else [])
        rows.append({"id": rid, "plan_type": "budget", **snap,
                     "analytics": {"trend_type": analytics["trend_type"]}, "request_params": params,
                     "tags": ["budget", *outcome, *tags]})
    for rid, params, tags in GOAL:
        snap = _snapshot(goal_simulate, params, {"rolling": {}, "categories": []})
        label = snap["projected_outcomes"]["feasibility_label"].lower()
        rows.append({"id": rid, "plan_type": "goal", **snap, "analytics": {}, "request_params": params,
                     "tags": ["goal", label, *tags]})
    for rid, params, tags in INVEST:
        snap = _snapshot(invest_allocate, params, {"rolling": {}, "categories": []})
        rows.append({"id": rid, "plan_type": "invest", **snap, "analytics": {}, "request_params": params,
                     "tags": ["invest", *tags]})
    return rows


def main() -> None:
    rows = build()
    OUT.write_text("\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n", encoding="utf-8")
    labels = [(r["id"], r["projected_outcomes"].get("feasibility_label") or
               r["projected_outcomes"].get("budget_allocation", {}).get("status") or
               r["projected_outcomes"].get("risk_profile")) for r in rows]
    print(f"wrote {len(rows)} plans to {OUT}")
    for rid, label in labels:
        print(f"  {rid}: {label}")


if __name__ == "__main__":
    main()

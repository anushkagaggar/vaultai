"""Prompts for the plan explanations: budget_explain, goal_explain and invest_explain.

Each builder takes the plan's deterministic results and returns the chat messages. The LLM only
narrates: every number it may use is in the user message, and the *_filter node afterwards removes
hedging and advice and redacts any number that is not in the plan (agents/filters/).

HISTORY
  explanation.v1  2026-12-10  V3 prompts, moved here word for word from agents/{budget,goal,invest}/nodes.py.
"""
from __future__ import annotations

VERSION = "explanation.v1"


def budget(outcomes: dict, assumptions: dict, analytics: dict) -> list[dict]:
    allocation  = outcomes.get("budget_allocation", {})
    alloc_lines = "\n".join(
        f"  {a['category']}: Rs.{a['allocated']:,.0f}"
        + (f" (cut Rs.{a['cut_amount']:,.0f})" if a.get("cut_amount", 0) > 0 else "")
        for a in allocation.get("allocations", [])
    ) or "  No breakdown available."

    system_prompt = (
        "You are a financial planning assistant. Explain this budget plan in plain "
        "English. STRICT RULES: (1) Use ONLY the numbers shown in the user message. "
        "(2) Do not speculate, estimate, or add numbers not listed. "
        "(3) Write exactly 3-5 sentences. (4) Address the user directly."
    )
    user_content = (
        f"Budget plan:\n"
        f"Monthly income: Rs.{assumptions.get('income_monthly', 0):,.0f}\n"
        f"Monthly savings: Rs.{outcomes.get('monthly_savings', 0):,.2f} "
        f"({outcomes.get('savings_rate', 0):.1f}% of income)\n"
        f"Annual savings: Rs.{outcomes.get('annual_savings', 0):,.2f}\n"
        f"Budget status: {allocation.get('status', 'unknown')}\n"
        f"Savings target: Rs.{assumptions.get('savings_target_amt', 0):,.0f}/month\n"
        f"Spending trend: {analytics.get('trend_type', 'unknown')}\n"
        f"Category allocations:\n{alloc_lines}"
    )
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}]


def goal(outcomes: dict, assumptions: dict) -> list[dict]:
    label     = outcomes.get("feasibility_label", "UNKNOWN")
    target    = assumptions.get("target_amount", 0)
    horizon   = assumptions.get("horizon_months", 0)
    goal_type = assumptions.get("goal_type", "goal")
    monthly   = assumptions.get("monthly_savings", 0)
    current   = assumptions.get("current_savings", 0)
    gap       = outcomes.get("gap_amount", 0)
    surplus   = outcomes.get("surplus", 0)
    contrib   = outcomes.get("contribution_required", 0)
    months_to = outcomes.get("months_to_goal")

    system_prompt = (
        "You are a financial planning assistant. Explain this goal feasibility "
        "result in plain English. STRICT RULES: "
        "(1) Use ONLY the numbers shown in the user message. "
        "(2) Do NOT predict market returns or add numbers not listed. "
        "(3) Write exactly 3-5 sentences. "
        "(4) Address the user directly. "
        "(5) Be direct about whether the goal is achievable."
    )
    months_to_str = f"{months_to} months" if months_to else "not within the horizon"
    user_content = (
        f"Goal feasibility result:\n"
        f"Goal type: {goal_type}\n"
        f"Target amount: Rs.{target:,.0f}\n"
        f"Horizon: {horizon} months\n"
        f"Current savings: Rs.{current:,.0f}\n"
        f"Monthly savings: Rs.{monthly:,.0f}/month\n"
        f"Result: {label}\n"
        f"Projected balance at end: Rs.{outcomes.get('projected_balance', 0):,.0f}\n"
        f"Gap (if any): Rs.{gap:,.0f}\n"
        f"Surplus (if any): Rs.{surplus:,.0f}\n"
        f"Months to reach goal: {months_to_str}\n"
        f"Monthly contribution required to reach goal: Rs.{contrib:,.0f}\n"
    )
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}]


def invest(outcomes: dict, assumptions: dict) -> list[dict]:
    profile  = outcomes.get("risk_profile", "moderate")
    amount   = assumptions.get("investment_amount", 0)
    horizon  = assumptions.get("horizon_months", 36)
    rfr      = assumptions.get("risk_free_rate_pct", 6.5)

    system_prompt = (
        "You are a financial planning assistant. Explain this investment "
        "allocation in plain English. STRICT RULES: "
        "(1) Use ONLY the numbers provided. "
        "(2) Do NOT mention historical returns, market predictions, or future prices. "
        "(3) Do NOT say what returns the user will earn. "
        "(4) Write exactly 3-5 sentences. "
        "(5) Address the user directly."
    )
    user_content = (
        f"Investment allocation:\n"
        f"Total: Rs.{amount:,.0f}\n"
        f"Risk profile: {profile}\n"
        f"Horizon: {horizon} months\n"
        f"Risk-free rate: {rfr:.1f}%\n\n"
        f"Allocation:\n"
        f"  Equity: {outcomes.get('equity_pct', 0):.0f}%"
        f" (Rs.{outcomes.get('equity_amount', 0):,.0f})\n"
        f"  Debt:   {outcomes.get('debt_pct', 0):.0f}%"
        f" (Rs.{outcomes.get('debt_amount', 0):,.0f})\n"
        f"  Liquid: {outcomes.get('liquid_pct', 0):.0f}%"
        f" (Rs.{outcomes.get('liquid_amount', 0):,.0f})\n"
    )
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}]

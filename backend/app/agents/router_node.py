"""
VaultAI V3 — agents/router_node.py
====================================
Rule-based intent classifier. No LLM. No ML. Zero randomness.

The spec is explicit:
    "RULE: This node is 100% rule-based. No LLM. No ML.
     Routing errors are system failures — they must never be non-deterministic."

This means the classifier must be:
  1. Deterministic  — same input always produces the same PlanType
  2. Exhaustive     — every possible input produces exactly one output
  3. Auditable      — the match reason is recorded in state for the trace
  4. Testable       — 10 benchmark strings from the spec must pass (Phase 2 exit)

CLASSIFICATION STRATEGY
-----------------------
Two-pass approach:

  Pass 1 — request_params first.
    If the FastAPI route sets plan_type explicitly (e.g. POST /plans/budget
    always sets {"_plan_type": "budget"}), skip NLP entirely.
    This is how the direct API endpoints work — no ambiguity.

  Pass 2 — keyword matching on user_message.
    Normalise to lowercase. Check keyword groups in priority order.
    Priority matters: "what if I reduce my budget" contains both
    SIMULATE ("what if", "reduce") and BUDGET ("budget") keywords.
    SIMULATE wins because it's checked first — the user asked a
    what-if question, not for a budget plan.

    Priority order (highest to lowest):
      1. COMBINED  — "review everything", "full plan", "all three"
      2. SIMULATE  — "what if", "scenario", "reduce", "cut"
      3. BUDGET    — "budget", "save", "spend", "expense", "salary"
      4. INVEST    — "invest", "allocate", "portfolio", "where to put"
      5. GOAL      — "goal", "plan for", "target", "buy a", "save for"
      6. UNKNOWN   — fallback if nothing matched

WHY PRIORITY ORDER MATTERS
---------------------------
"what if I reduce my grocery budget" → SIMULATE (not BUDGET)
  because the user is asking a hypothetical, not requesting a budget plan.

"help me save for a car" → GOAL (not BUDGET)
  because "save for" + an object = goal, not general savings advice.

"I want to invest my savings in mutual funds" → INVEST (not BUDGET/GOAL)
  because "invest" + "mutual funds" = allocation request.

The priority ordering encodes these precedence rules explicitly so any
future change to the rules is visible in the keyword lists, not buried
in conditional logic.

MATCH RESULT
------------
classify_intent() returns a ClassificationResult dataclass (not just
a PlanType) so the node can record:
  - which plan_type was chosen
  - which keyword triggered the match (for audit_payload)
  - whether it came from request_params override or message analysis

Author: VaultAI V3
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.agents.State import (
    VaultAIState,
    PlanType,
    append_trace,
)


# ---------------------------------------------------------------------------
# Keyword registry
# ---------------------------------------------------------------------------
# Each entry: (PlanType, [keyword_or_phrase, ...])
# Matched as whole words (with a few endings, see _ENDINGS) after lowercasing; Devanagari as substrings.
# Priority = order in this list (first match wins). A keyword right after "don't"/"not"/"no" is skipped.

_KEYWORD_RULES: list[tuple[PlanType, list[str]]] = [
    (
        PlanType.COMBINED,
        [
            "review everything",
            "full review",
            "full plan",
            "all three",
            "combined",
            "complete plan",
            # not bare "everything": "thanks for everything, bye" is not a plan request (V7 router eval r085)
            "everything reviewed",
            "check everything",
            "look at everything",
            "overall plan",
        ],
    ),
    (
        PlanType.SIMULATE,
        [
            "what if",
            "scenario",
            "what happens if",
            "if i reduce",
            "if i cut",
            "if i increase",
            "simulate",
            "hypothetical",
            "project what",
            # Hindi / Hinglish: "agar ... to kya" = "if ... then what"
            "agar main",
            "agar mai",
            "अगर",
        ],
    ),
    (
        PlanType.BUDGET,
        [
            "budget",
            # NOTE: "help me save" intentionally removed — it fires before
            # GOAL's "save for" keyword and misroutes "help me save for X".
            # "save more" and "spend less" still cover pure savings-advice queries.
            "how much can i save",
            "spending",
            "expenses",
            "monthly spend",
            "cut costs",
            "reduce expenses",
            "where does my money go",
            "track spending",
            "save more",
            "spend less",
            "running out of money",
            "out of money",
            "overspending",
            # Hinglish / Hindi
            "kharcha",
            "kharche",
            "kharch",
            "बजट",
            "खर्च",
        ],
    ),
    (
        PlanType.INVEST,
        [
            "invest",
            "investment",
            "allocate",
            "allocation",
            "portfolio",
            "mutual fund",
            "stocks",
            "equity",
            "where to put",
            "where should i put",
            "risk profile",
            "sip",
            "fixed deposit",
            "fd",           # whole word only, so "fd" no longer matches inside other words
            "debt fund",
            # Hinglish / Hindi: "paise kahan lagaun" = "where do I put money"
            "kahan lagaun",
            "kahan lagau",
            "kahan lagayein",
            "nivesh",
            "निवेश",
        ],
    ),
    (
        PlanType.GOAL,
        [
            "goal",
            "plan for",
            "save for",
            "saving for",
            "target",
            "buy a",
            "buy my",
            "afford",
            "down payment",
            "emergency fund",
            "how long",
            "how many months",
            "when can i",
            "pay off",
            "debt payoff",
            "trip to",
            "travel to",
            "vacation",
            "loan",
            "repay",
            # Hinglish / Hindi: "kharidni hai" = "want to buy"
            "kharidna",
            "kharidni",
            "kharidne",
            "lakshya",
            "खरीद",
            "लक्ष्य",
        ],
    ),
    (
        # Weak budget hints, checked LAST: "my salary is 60k, how should I allocate it across mutual funds"
        # is an invest question that merely mentions a salary (V7 router eval r019).
        PlanType.BUDGET,
        [
            "salary",
            "income",
        ],
    ),
]

# Word endings a keyword may take: invest -> invests / investing / investment, goal -> goals. Not "ed": that made
# "targeted ads" a goal. Not free substrings: "sip" was found in "gossip" and "sipping", "invest" in "investigate",
# "goal" in "goalkeeper" (V7 router eval).
_ENDINGS = r"(?:s|es|ing|ment|ments)?"


def _keyword_pattern(keyword: str) -> re.Pattern:
    if keyword.isascii():
        return re.compile(r"\b" + re.escape(keyword) + _ENDINGS + r"\b", re.IGNORECASE)
    # Devanagari: vowel signs are not word characters to `re`, so \b would cut words apart; match as substring.
    return re.compile(re.escape(keyword))


# Compiled for performance — normalise once, match many times
_COMPILED_RULES: list[tuple[PlanType, list[re.Pattern]]] = [
    (plan_type, [_keyword_pattern(kw) for kw in keywords])
    for plan_type, keywords in _KEYWORD_RULES
]

# A keyword right after a negation does not count: "don't give me a full plan, just a budget" (V7 router eval r024).
# Not "no idea", "not sure", "don't know": those say the user is unsure, not that they don't want it
# ("I have no idea how to budget" is a budget request).
_NEGATION_BEFORE = re.compile(
    r"\b(?:(?:don'?t|do not)(?!\s+know)|not(?!\s+sure)|no(?!\s+idea)|never|without)\s+(?:\w+\s+){0,3}$",
    re.IGNORECASE,
)

# Last resort for typos ("bugdet"): a word one edit (or one swap of neighbours) away from a single-word keyword
# of 5+ letters. Short keywords are left out: "sip" or "fd" are one edit away from too many words.
_FUZZY_MIN_LEN = 5
_FUZZY_KEYWORDS: list[tuple[PlanType, str]] = [
    (plan_type, kw)
    for plan_type, keywords in _KEYWORD_RULES
    for kw in keywords
    if kw.isascii() and kw.isalpha() and len(kw) >= _FUZZY_MIN_LEN
]


def _one_edit_apart(a: str, b: str) -> bool:
    """True when a and b differ by one insert, delete, substitution or swap of two neighbouring letters."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    for i in range(len(long_)):
        if long_[:i] + long_[i + 1:] == short:
            return True
    return False


def _first_match(message: str) -> Optional[tuple[PlanType, str]]:
    for plan_type, patterns in _COMPILED_RULES:
        for pattern in patterns:
            for match in pattern.finditer(message):
                if _NEGATION_BEFORE.search(message[:match.start()]):
                    continue
                return plan_type, match.group(0)
    return None


def _fuzzy_match(message: str) -> Optional[tuple[PlanType, str]]:
    words = re.findall(r"[a-z]+", message)
    for plan_type, keyword in _FUZZY_KEYWORDS:
        for word in words:
            if len(word) >= _FUZZY_MIN_LEN - 1 and _one_edit_apart(word, keyword):
                return plan_type, word
    return None


# ---------------------------------------------------------------------------
# Classification result
# ---------------------------------------------------------------------------

@dataclass
class ClassificationResult:
    """
    Result of classify_intent(). Carries the match evidence so
    the node can write an informative audit trail entry.
    """
    plan_type: PlanType
    source: str          # "request_params" | "keyword_match" | "fallback"
    matched_keyword: Optional[str]   # the keyword that triggered the match
    confidence: str      # "high" | "medium" | "low"
                         # high   = request_params override or unambiguous keyword
                         # medium = single keyword match
                         # low    = fallback (UNKNOWN)


# ---------------------------------------------------------------------------
# Core classification logic (pure function — no state dependency)
# ---------------------------------------------------------------------------

def classify_intent(
    user_message: str,
    request_params: dict,
) -> ClassificationResult:
    """
    Classify the user's intent into a PlanType.

    Pure function — takes message + params, returns ClassificationResult.
    No side effects. Deterministic. Safe to call in tests without state.

    Pass 1: Check request_params for an explicit "_plan_type" override.
            The FastAPI direct endpoints (/plans/budget, /plans/invest, etc.)
            inject this so the router is bypassed cleanly.

    Pass 2: Keyword matching on user_message, priority order.

    Pass 3: Fallback to UNKNOWN if nothing matched.

    Args:
        user_message:    Raw message text from the user.
        request_params:  Dict from the API request body.

    Returns:
        ClassificationResult with plan_type, source, matched_keyword, confidence.
    """
    # --- Pass 1: explicit override from request_params ---
    explicit = request_params.get("_plan_type")
    if explicit:
        try:
            forced_type = PlanType(explicit)
            return ClassificationResult(
                plan_type=forced_type,
                source="request_params",
                matched_keyword=None,
                confidence="high",
            )
        except ValueError:
            # Invalid value in _plan_type — fall through to keyword matching
            pass

    # --- Pass 2: keyword matching ---
    message_lower = user_message.lower().strip()

    found = _first_match(message_lower)
    if found:
        return ClassificationResult(
            plan_type=found[0],
            source="keyword_match",
            matched_keyword=found[1],
            confidence="high",
        )

    # --- Pass 2b: a keyword with a typo ---
    found = _fuzzy_match(message_lower)
    if found:
        return ClassificationResult(
            plan_type=found[0],
            source="fuzzy_match",
            matched_keyword=found[1],
            confidence="medium",
        )

    # --- Pass 3: fallback ---
    return ClassificationResult(
        plan_type=PlanType.UNKNOWN,
        source="fallback",
        matched_keyword=None,
        confidence="low",
    )


# ---------------------------------------------------------------------------
# LangGraph node
# ---------------------------------------------------------------------------

def intent_classifier_node(state: VaultAIState) -> VaultAIState:
    """
    LangGraph node: intent_classifier

    Reads:  state["user_message"], state["request_params"]
    Writes: state["plan_type"], state["graph_trace"], state["audit_payload"]

    This is the function registered in graph.py as:
        builder.add_node("intent_classifier", intent_classifier_node)

    It is deterministic. The same user_message always produces the
    same plan_type. Routing errors are system failures.
    """
    trace = append_trace(state, "intent_classifier")

    result = classify_intent(
        user_message=state.get("user_message", ""),
        request_params=state.get("request_params", {}),
    )

    # Record classification evidence in audit_payload
    existing_payload = state.get("audit_payload") or {}
    updated_payload = {
        **existing_payload,
        "classification": {
            "plan_type":        result.plan_type.value,
            "source":           result.source,
            "matched_keyword":  result.matched_keyword,
            "confidence":       result.confidence,
            "user_message":     state.get("user_message", ""),
        },
    }

    return {
        **state,
        "plan_type":     result.plan_type,
        "graph_trace":   trace,
        "audit_payload": updated_payload,
    }
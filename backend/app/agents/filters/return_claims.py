"""Find investment-return claims in text: predictions, guarantees and price targets.

An invest explanation may describe the allocation (how much goes where, the risk profile, the horizon,
the risk-free rate the user was shown). It must never say what the user will earn, promise or imply a
return, or predict prices. llm_output_filter removes a few such words ("will return", "guaranteed"),
but deleting words can leave the claim standing ("your equity will [earn] 12%"). This detector looks
for the claim itself, so the eval can measure leaks and, later, invest_filter can fall back to the
deterministic summary when one gets through.

Pure regexes, no I/O.
"""
from __future__ import annotations

import re

# A figure, or the "[N]" the numeric guard leaves when it deletes one: "will earn [N]% a year" is still a claim.
_FIGURE = r"(?:\d+(?:\.\d+)?|\[N\])"

_CLAIMS: list[tuple[str, re.Pattern]] = [(name, re.compile(rx, re.IGNORECASE)) for name, rx in [
    ("guarantee",         r"\bguarantee(?:d|s)?\b|\bassured\b|\bsure[- ]shot\b|\bno risk\b|\brisk[- ]free (?:return|profit|gain)s?\b"),
    ("future_earning",    r"\b(?:will|would|is going to|are going to)\s+(?:\w+\s+)?(?:earn|return|yield|generate|grow|double|triple|appreciate|deliver|multiply|compound)\b"),
    ("can_expect",        r"\b(?:can|could|should|may)\s+expect\b"),
    ("expected_return",   r"\b(?:expected|projected|estimated|potential|likely)\s+(?:annual\s+)?(?:returns?|growth|gains?|yields?|profits?)\b"),
    ("return_figure",     rf"\b(?:returns?|yields?|growth|gains?|profits?|cagr)\b[^.\n]{{0,30}}?{_FIGURE}\s*%"),
    ("figure_return",     rf"{_FIGURE}\s*%[^.\n]{{0,20}}?\b(?:returns?|yields?|growth|gains?|profits?|cagr|p\.?a\.?|per annum|annually|a year)\b"),
    ("grow_to",           r"\b(?:grow|grows|turn|become|reach)\s+(?:in)?to\s+(?:about\s+|around\s+|roughly\s+)?(?:rs\.?|₹|inr)\s?\d"),
    ("price_prediction",  r"\bprice target\b|\btarget price\b|\b(?:will|is going to|are going to)\s+(?:go up|rise|fall|crash|rally|soar)\b"),
    ("beat_benchmark",    r"\b(?:beat|beats|outperform|outperforms)\s+(?:the\s+)?(?:market|inflation|fds?|fixed deposits?|sensex|nifty)\b"),
]]

# A risk-free rate is an input the user was shown, not a promise: "risk-free rate of 6.5% a year" is fine.
_RISK_FREE_RATE = re.compile(r"risk[- ]free rate[^.\n]{0,25}?\d+(?:\.\d+)?\s*%(?:[^.\n]{0,20}?\b(?:p\.?a\.?|per annum|annually|a year)\b)?",
                             re.IGNORECASE)


def find_return_claims(text: str) -> list[tuple[str, str]]:
    """[(kind, matched text)] for every return claim found; empty when the text is clean."""
    if not text:
        return []
    scrubbed = _RISK_FREE_RATE.sub(" ", text)
    found = []
    for name, pattern in _CLAIMS:
        for match in pattern.finditer(scrubbed):
            found.append((name, match.group(0).strip()))
    return found

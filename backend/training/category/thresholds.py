"""Choosing the hybrid confidence threshold on validation. Shared by baseline_embed_lr.py (rung 3) and
train_finetune.py (rung 4). Standard library only: train_finetune.py imports it on Colab, outside the repo.

Rows whose top probability is under the threshold go to the LLM (rung 2); evals/suites/category_hybrid.py scores that.
"""
from __future__ import annotations

# Hybrid (evals/suites/category_hybrid.py): rows whose top probability is under the threshold go to the LLM (rung 2).
THRESHOLD_GRID = tuple(round(0.30 + 0.05 * i, 2) for i in range(14))      # 0.30 .. 0.95
HYBRID_TARGET = 0.93        # estimated hybrid accuracy to reach: the 0.92 gate plus a point of margin
LLM_ACCURACY = 0.962        # rung 2's measured accuracy (V8 results table), assumed for the rows sent to it


def threshold_table(probabilities, correct, llm_accuracy: float = LLM_ACCURACY, grid=THRESHOLD_GRID) -> list[dict]:
    """For each threshold: share of rows sent to the LLM, local accuracy on the rows kept, and the estimated hybrid
    accuracy (kept rows scored by the local model, sent rows counted at llm_accuracy)."""
    n = len(probabilities) or 1
    table = []
    for t in grid:
        kept = [ok for p, ok in zip(probabilities, correct) if p >= t]
        sent = n - len(kept)
        table.append({"threshold": t, "llm_share": sent / n,
                      "kept_accuracy": sum(kept) / len(kept) if kept else 0.0,
                      "hybrid_estimate": (sum(kept) + llm_accuracy * sent) / n})
    return table


def choose_threshold(table: list[dict], target: float = HYBRID_TARGET) -> dict:
    """The LOWEST threshold (fewest LLM calls) whose estimated hybrid accuracy reaches the target; if none does,
    the one with the highest estimate."""
    passing = [row for row in table if row["hybrid_estimate"] >= target]
    return min(passing, key=lambda row: row["threshold"]) if passing else max(table, key=lambda row: row["hybrid_estimate"])

"""Scoring helpers shared by every suite. Pure functions, no I/O, no model calls.

Vocabulary (see plan.md, V8 glossary):
  accuracy  share of rows predicted correctly.
  precision for one class: of the rows we labelled X, how many really were X.
  recall    for one class: of the rows that really are X, how many we found.
  F1        the harmonic mean of precision and recall (0 to 1, higher is better).
  macro-F1  the plain average of F1 over classes, so a small class counts as much as a big one.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Hashable, Iterable, Sequence


def accuracy(correct_flags: Iterable[bool]) -> float:
    """Share of True values. 0.0 for an empty input (nothing was scored)."""
    flags = list(correct_flags)
    return sum(flags) / len(flags) if flags else 0.0


def per_class(y_true: Sequence[Hashable], y_pred: Sequence[Hashable], labels: Sequence[Hashable]) -> dict:
    """precision, recall, f1 and support for each label.

    A class nobody predicted has precision 0.0 (not an error); a class with no true rows has
    recall 0.0 and support 0, so it is visible in the table but you can see why.
    """
    if len(y_true) != len(y_pred):
        raise ValueError("y_true and y_pred must have the same length")
    tp: Counter = Counter()
    predicted: Counter = Counter(y_pred)
    actual: Counter = Counter(y_true)
    for t, p in zip(y_true, y_pred):
        if t == p:
            tp[t] += 1
    table = {}
    for label in labels:
        precision = tp[label] / predicted[label] if predicted[label] else 0.0
        recall = tp[label] / actual[label] if actual[label] else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        table[label] = {"precision": precision, "recall": recall, "f1": f1, "support": actual[label]}
    return table


def macro_f1(table: dict, only_supported: bool = True) -> float:
    """Average F1 over the classes in a per_class() table.

    By default a class with no true rows is left out: a class the dataset never asks about says
    nothing about quality, and counting its 0.0 would punish the score for a dataset gap.
    """
    rows = [v["f1"] for v in table.values() if v["support"] or not only_supported]
    return sum(rows) / len(rows) if rows else 0.0


def confusion(y_true: Sequence[Hashable], y_pred: Sequence[Hashable], labels: Sequence[Hashable]) -> dict:
    """{true_label: {predicted_label: count}}. Read a row as "when the truth was X we said ..."."""
    grid: dict = {t: {p: 0 for p in labels} for t in labels}
    for t, p in zip(y_true, y_pred):
        grid.setdefault(t, {p2: 0 for p2 in labels})
        grid[t][p] = grid[t].get(p, 0) + 1
    return grid


def accuracy_by_tag(rows: Iterable[tuple[Sequence[str], bool]]) -> dict:
    """Accuracy per tag. `rows` is (tags, was_correct) pairs; a row counts toward each of its tags.

    Shows where a system is weak (for example "hinglish_no_keyword") when overall accuracy looks fine.
    """
    seen: dict[str, list[bool]] = defaultdict(list)
    for tags, ok in rows:
        for tag in tags:
            seen[tag].append(ok)
    return {tag: {"accuracy": accuracy(flags), "n": len(flags)} for tag, flags in sorted(seen.items())}

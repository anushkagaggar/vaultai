"""Gate: compare a SuiteResult with the minimums written in thresholds.yaml.

thresholds.yaml shape:

    router:
      accuracy: 0.90        # minimum; the run FAILS if the score is lower
      macro_f1: 0.85

A suite or metric with no entry is not gated (it is still printed). Every number in that file
should carry a comment saying why that value was chosen.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from evals.suites import SuiteResult

THRESHOLDS_PATH = Path(__file__).resolve().parent / "thresholds.yaml"


def load_thresholds(path: Optional[Path] = None) -> dict:
    """The parsed thresholds file ({} if it is empty). PyYAML is needed only when a gate is checked."""
    path = path or THRESHOLDS_PATH
    if not path.exists():
        return {}
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("PyYAML is needed to read thresholds.yaml: pip install -r requirements-dev.txt") from exc
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("thresholds.yaml must be a mapping of suite name to metric minimums")
    return data


def check(result: SuiteResult, thresholds: dict) -> list[str]:
    """Problems found (empty list = pass). A gated metric the suite did not report counts as a failure."""
    problems: list[str] = []
    for metric, minimum in (thresholds.get(result.name) or {}).items():
        if metric not in result.metrics:
            problems.append(f"{metric}: gated at {minimum} but the suite did not report it")
        elif result.metrics[metric] + 1e-9 < float(minimum):
            problems.append(f"{metric}: {result.metrics[metric]:.3f} is below the minimum {float(minimum):.3f}")
    return problems

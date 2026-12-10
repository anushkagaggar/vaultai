"""Turn SuiteResults into a markdown scorecard (for the terminal and PRs) and results.json (for tools)."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from evals.suites import SuiteResult

RESULTS_DIR = Path(__file__).resolve().parent / "results"   # git-ignored


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def render_suite(result: SuiteResult, gate_problems: Optional[list[str]] = None, max_failures: int = 25) -> str:
    """Markdown for one suite: headline numbers, weak spots, per-class table, confusion matrix, failures."""
    lines = [f"## {result.name}  ({result.n} rows)", ""]
    shown = {k: v for k, v in result.meta.items() if k != "dataset"}
    if shown:
        lines += ["_" + ", ".join(f"{k}: {v}" for k, v in shown.items()) + "_", ""]
    for key, value in result.metrics.items():
        lines.append(f"- **{key}**: {_pct(value)}")
    if gate_problems is not None:
        lines.append(f"- **gate**: {'PASS' if not gate_problems else 'FAIL'}")
        lines.extend(f"  - {problem}" for problem in gate_problems)
    lines.append("")

    by_tag = result.details.get("by_tag")
    if by_tag:
        lines += ["### Accuracy by tag (weakest first)", "", _row(["tag", "accuracy", "rows"]), _row(["---", "---", "---"])]
        for tag, stats in sorted(by_tag.items(), key=lambda kv: (kv[1]["accuracy"], kv[0])):
            lines.append(_row([tag, _pct(stats["accuracy"]), str(stats["n"])]))
        lines.append("")

    table = result.details.get("per_class")
    if table:
        lines += ["### Per class", "", _row(["class", "precision", "recall", "f1", "rows"]), _row(["---"] * 5)]
        for label, s in table.items():
            lines.append(_row([label, _pct(s["precision"]), _pct(s["recall"]), _pct(s["f1"]), str(s["support"])]))
        lines.append("")

    grid = result.details.get("confusion")
    if grid:
        labels = list(grid)
        lines += ["### Confusion (rows = expected, columns = got)", "", _row(["expected \\ got"] + labels), _row(["---"] * (len(labels) + 1))]
        for true_label in labels:
            lines.append(_row([true_label] + [str(grid[true_label].get(p, 0)) for p in labels]))
        lines.append("")

    if result.failures:
        lines.append(f"### Failures ({len(result.failures)})")
        lines.append("")
        for failure in result.failures[:max_failures]:
            keyword = f", matched `{failure['matched_keyword']}`" if failure.get("matched_keyword") else ""
            lines.append(f"- `{failure['id']}` {failure['text']!r}: expected **{failure['expected']}**, got **{failure['got']}**{keyword}")
        if len(result.failures) > max_failures:
            lines.append(f"- ... and {len(result.failures) - max_failures} more (all are in results.json)")
        lines.append("")
    return "\n".join(lines)


def write_results(results: list[SuiteResult], out_dir: Optional[Path] = None) -> Path:
    """Save results.json (every suite, every failure) and return its path."""
    out_dir = out_dir or RESULTS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "results.json"
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "suites": [asdict(r) for r in results],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path

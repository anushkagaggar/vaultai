"""Command line runner.

    cd backend
    python -m evals.run --suite router        # one suite
    python -m evals.run --suite all           # every registered suite
    python -m evals.run --suite router --gate # exit code 1 if thresholds.yaml is not met (used by CI)

Prints a markdown scorecard and writes evals/results/results.json (git-ignored).
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from evals import report, thresholds
from evals.suites import SuiteResult, load_suite, suite_names


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description="Run VaultAI evaluation suites.")
    parser.add_argument("--suite", required=True, help=f"suite name or 'all' ({', '.join(suite_names())})")
    parser.add_argument("--gate", action="store_true", help="fail (exit code 1) when a metric is below thresholds.yaml")
    parser.add_argument("--no-write", action="store_true", help="do not write evals/results/results.json")
    args = parser.parse_args(argv)

    names = suite_names() if args.suite == "all" else [args.suite]
    try:
        runners = [(name, load_suite(name)) for name in names]
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2

    limits = thresholds.load_thresholds() if args.gate else {}
    results: list[SuiteResult] = []
    gate_failed = False

    print("# VaultAI eval scorecard\n")
    for name, run in runners:
        result = run(args)
        results.append(result)
        problems = thresholds.check(result, limits) if args.gate else None
        gate_failed = gate_failed or bool(problems)
        print(report.render_suite(result, problems))

    if not args.no_write:
        print(f"Saved {report.write_results(results)}")
    return 1 if gate_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

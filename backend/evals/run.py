"""Command line runner.

    cd backend
    python -m evals.run --suite router        # one suite
    python -m evals.run --suite all           # every registered suite
    python -m evals.run --suite router --gate # exit code 1 if thresholds.yaml is not met (used by CI)

LLM suites (expense_parse, ...) call the model live by default:
    python -m evals.run --suite expense_parse --record   # call the model and save replies (evals/recorded/)
    python -m evals.run --suite expense_parse --replay   # answer from the saved replies: no network, no key
    python -m evals.run --suite rag_groundedness --record-missing   # reuse saved replies, record only new requests
Deterministic suites (router) ignore these flags.

Prints a markdown scorecard and writes evals/results/results.json (git-ignored).
    python -m evals.run --suite all --replay --mlflow     # also log each suite as an MLflow run (evals/tracking.py)
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from evals import report, thresholds, tracking
from evals.suites import SuiteResult, all_suite_names, load_suite, suite_names


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description="Run VaultAI evaluation suites.")
    parser.add_argument("--suite", required=True, help=f"suite name or 'all' ({', '.join(suite_names())})")
    parser.add_argument("--gate", action="store_true", help="fail (exit code 1) when a metric is below thresholds.yaml")
    parser.add_argument("--no-write", action="store_true", help="do not write evals/results/results.json")
    parser.add_argument("--mlflow", action="store_true",
                        help="log each suite as an MLflow run (server: MLFLOW_TRACKING_URI, default 127.0.0.1:5000)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true", help="LLM suites: call the model and save its replies")
    mode.add_argument("--replay", action="store_true", help="LLM suites: answer from saved replies (no network)")
    mode.add_argument("--record-missing", action="store_true",
                      help="LLM suites: reuse saved replies, call the model only for new requests, save the result")
    args = parser.parse_args(argv)
    # Devanagari rows must not crash the scorecard when output is piped or redirected with a non-UTF-8 code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    args.llm_mode = ("record" if args.record else "replay" if args.replay
                     else "update" if args.record_missing else "live")

    names = all_suite_names() if args.suite == "all" else [args.suite]
    try:
        runners = [(name, load_suite(name)) for name in names]
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2

    mlflow = None
    if args.mlflow:
        try:
            mlflow = tracking.connect()
        except tracking.TrackingError as exc:
            print(exc, file=sys.stderr)
            return 2
        git = tracking.git_state()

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
        if mlflow is not None:
            run_id = tracking.log_suite(mlflow, result, problems, git)
            print(f"Logged to MLflow: experiment {tracking.EXPERIMENT_PREFIX}{name}, run {run_id}\n")

    if not args.no_write:
        print(f"Saved {report.write_results(results)}")
    return 1 if gate_failed else 0


def _load_env() -> None:
    """Read backend/.env (GROQ_API_KEY, model overrides) the way the server does at start-up.

    Only on the command line: main() is also called by tests, which must never see real keys.
    Values already set in the shell win over the file.
    """
    from pathlib import Path

    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)


if __name__ == "__main__":
    _load_env()
    raise SystemExit(main())

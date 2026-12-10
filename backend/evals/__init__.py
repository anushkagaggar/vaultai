"""VaultAI V7: evaluation harness.

Run from the backend folder:

    python -m evals.run --suite router

A *suite* scores one piece of the system against a labelled dataset in evals/datasets/.
Deterministic suites (router) call plain code; LLM suites (later phases) call the model or
replay recorded answers. Every suite returns the same SuiteResult, so one runner, one
scorecard and one set of thresholds cover all of them.
"""

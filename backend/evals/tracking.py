"""Log eval runs to MLflow, so runs can be compared side by side (prompt v3 vs v4, one model vs another).

    docker compose -f ops/docker-compose.yml --profile mlflow up -d     # server on http://127.0.0.1:5000
    cd backend
    python -m evals.run --suite all --replay --mlflow

One MLflow experiment per suite ("vaultai-evals/<suite>"), one run per suite per eval run:
  params     everything in SuiteResult.meta that identifies the run (model, judge, prompt_version, llm_mode,
             dataset), plus the git commit, whether the tree had uncommitted changes, and a fingerprint of the
             dataset file (so two runs on different data are never compared by mistake)
  metrics    the headline metrics (the ones thresholds.yaml gates), and accuracy per tag as "tag.<name>"
  tags       gate = pass / fail / not_checked, rows, and the gate problems if any
  artifacts  scorecard.md, failures.jsonl (one wrong row per line), result.json (the whole SuiteResult)

Off unless --mlflow is given: tests and CI never need a server. The tracking server address comes from
MLFLOW_TRACKING_URI (default http://127.0.0.1:5000). Only synthetic eval data is logged; a run over private data
(evals/private/) logs its failures too, so it must go to a local server only.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from evals import report
from evals.suites import SuiteResult

DEFAULT_URI = "http://127.0.0.1:5000"
EXPERIMENT_PREFIX = "vaultai-evals/"
DATASET_DIR = Path(__file__).resolve().parent / "datasets"
_PARAM_KEYS = ("model", "judge", "prompt_version", "judge_version", "llm_mode", "dataset", "deterministic")
_MAX_PARAM_CHARS = 500


class TrackingError(RuntimeError):
    """MLflow is not installed or the server cannot be reached."""


def _mlflow():
    try:
        import mlflow
    except ImportError:
        raise TrackingError("mlflow is not installed: pip install -r requirements-dev.txt") from None
    return mlflow


def _git(*args: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10,
                             cwd=Path(__file__).resolve().parent)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git_state() -> dict:
    commit = _git("rev-parse", "--short", "HEAD") or "unknown"
    status = _git("status", "--porcelain")
    return {"git_commit": commit, "git_dirty": "unknown" if status is None else str(bool(status)).lower()}


def dataset_fingerprint(meta: dict) -> Optional[str]:
    name = meta.get("dataset")
    path = DATASET_DIR / name if name else None
    if not path or not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def run_params(result: SuiteResult, git: dict) -> dict:
    params = {k: str(result.meta[k])[:_MAX_PARAM_CHARS] for k in _PARAM_KEYS if k in result.meta}
    params.update(git)
    fingerprint = dataset_fingerprint(result.meta)
    if fingerprint:
        params["dataset_sha"] = fingerprint
    params["rows"] = str(result.n)
    return params


def run_metrics(result: SuiteResult) -> dict:
    out = {k: float(v) for k, v in result.metrics.items() if isinstance(v, (int, float))}
    for tag, row in (result.details.get("by_tag") or {}).items():
        accuracy = row.get("accuracy") if isinstance(row, dict) else None
        if isinstance(accuracy, (int, float)):
            out[f"tag.{tag}"] = float(accuracy)
    seconds = result.meta.get("seconds")
    if isinstance(seconds, (int, float)):
        out["seconds"] = float(seconds)
    return out


def run_name(result: SuiteResult) -> str:
    if result.meta.get("deterministic"):
        return f"{result.name} · deterministic"
    version = result.meta.get("prompt_version") or "run"
    return f"{version} · {result.meta.get('llm_mode', 'n/a')}"


def gate_tag(problems: Optional[list[str]]) -> str:
    if problems is None:
        return "not_checked"
    return "fail" if problems else "pass"


def connect(uri: Optional[str] = None):
    """Point MLflow at the server and check it answers, BEFORE any suite runs (a record run takes minutes)."""
    mlflow = _mlflow()
    uri = uri or os.getenv("MLFLOW_TRACKING_URI") or DEFAULT_URI
    mlflow.set_tracking_uri(uri)
    try:
        mlflow.search_experiments(max_results=1)
    except Exception as exc:                                   # MLflow raises several types; any of them means "down"
        raise TrackingError(f"MLflow server at {uri} did not answer ({type(exc).__name__}). Start it with "
                            "'docker compose -f ops/docker-compose.yml --profile mlflow up -d' "
                            "or set MLFLOW_TRACKING_URI.") from None
    return mlflow


def log_suite(mlflow, result: SuiteResult, problems: Optional[list[str]], git: Optional[dict] = None) -> str:
    """Log one suite's result as one MLflow run; returns the run id."""
    git = git or git_state()
    mlflow.set_experiment(EXPERIMENT_PREFIX + result.name)
    with mlflow.start_run(run_name=run_name(result)) as run:
        mlflow.log_params(run_params(result, git))
        mlflow.log_metrics(run_metrics(result))
        tags = {"gate": gate_tag(problems), "suite": result.name}
        if problems:
            tags["gate_problems"] = "; ".join(problems)[:_MAX_PARAM_CHARS]
        mlflow.set_tags(tags)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "scorecard.md").write_text(report.render_suite(result, problems), encoding="utf-8")
            (folder / "failures.jsonl").write_text(
                "".join(json.dumps(f, ensure_ascii=False, default=str) + "\n" for f in result.failures),
                encoding="utf-8")
            (folder / "result.json").write_text(
                json.dumps(asdict(result), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
            mlflow.log_artifacts(str(folder))
        return run.info.run_id

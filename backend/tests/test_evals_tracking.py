"""V7 MLflow tracking: what gets logged per suite, and the runner's --mlflow flag. A fake MLflow records the calls,
so no server and no mlflow install are needed."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from evals import run as runner
from evals import tracking
from evals.suites import SuiteResult


class FakeMlflow:
    def __init__(self):
        self.runs = []

    def set_experiment(self, name):
        self.runs.append({"experiment": name})

    def start_run(self, run_name):
        self.runs[-1]["name"] = run_name
        fake = self

        class _Run:
            info = SimpleNamespace(run_id=f"run{len(fake.runs)}")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        return _Run()

    def log_params(self, params):
        self.runs[-1]["params"] = params

    def log_metrics(self, metrics):
        self.runs[-1]["metrics"] = metrics

    def set_tags(self, tags):
        self.runs[-1]["tags"] = tags

    def log_artifacts(self, folder):
        self.runs[-1]["artifacts"] = {p.name: p.read_text(encoding="utf-8") for p in Path(folder).iterdir()}


RESULT = SuiteResult(
    name="explanation", n=2,
    metrics={"row_accuracy": 0.5, "faithful_raw": 1.0},
    failures=[{"id": "x_goal_05", "text": "goal plan", "expected": "3-5 sentences", "got": "2 sentences"}],
    details={"by_tag": {"goal": {"accuracy": 0.5, "n": 2}}},
    meta={"dataset": "explanation.jsonl", "model": "openai/gpt-oss-20b", "prompt_version": "explanation.v1",
          "llm_mode": "replay", "seconds": 0.1, "recordings": {"hits": 2}},
)


def test_log_suite_logs_params_metrics_tags_and_artifacts():
    fake = FakeMlflow()
    run_id = tracking.log_suite(fake, RESULT, ["row_accuracy 50.0% < 96.0%"], {"git_commit": "abc1234", "git_dirty": "false"})
    logged = fake.runs[0]
    assert run_id == "run1" and logged["experiment"] == "vaultai-evals/explanation"
    assert logged["name"] == "explanation.v1 · replay"
    assert logged["params"]["prompt_version"] == "explanation.v1" and logged["params"]["git_commit"] == "abc1234"
    assert len(logged["params"]["dataset_sha"]) == 12 and logged["params"]["rows"] == "2"
    assert "recordings" not in logged["params"]                        # counters are not run identity
    assert logged["metrics"] == {"row_accuracy": 0.5, "faithful_raw": 1.0, "tag.goal": 0.5, "seconds": 0.1}
    assert logged["tags"]["gate"] == "fail" and "row_accuracy" in logged["tags"]["gate_problems"]
    assert json.loads(logged["artifacts"]["failures.jsonl"].strip())["id"] == "x_goal_05"
    assert "explanation" in logged["artifacts"]["scorecard.md"] and json.loads(logged["artifacts"]["result.json"])["n"] == 2


def test_gate_tag_and_run_name_for_a_deterministic_suite():
    assert [tracking.gate_tag(p) for p in (None, [], ["x"])] == ["not_checked", "pass", "fail"]
    router = SuiteResult(name="router", n=1, metrics={}, meta={"dataset": "router.jsonl", "deterministic": True})
    assert tracking.run_name(router) == "router · deterministic"


def test_runner_logs_each_suite_when_asked(monkeypatch, capsys):
    fake = FakeMlflow()
    monkeypatch.setattr(tracking, "connect", lambda: fake)
    monkeypatch.setattr(tracking, "git_state", lambda: {"git_commit": "abc1234", "git_dirty": "false"})
    assert runner.main(["--suite", "router", "--no-write", "--mlflow", "--gate"]) == 0
    assert fake.runs[0]["experiment"] == "vaultai-evals/router" and fake.runs[0]["tags"]["gate"] == "pass"
    assert "Logged to MLflow" in capsys.readouterr().out


def test_runner_stops_before_running_anything_when_mlflow_is_down(monkeypatch, capsys):
    def down():
        raise tracking.TrackingError("MLflow server at http://127.0.0.1:5000 did not answer")

    monkeypatch.setattr(tracking, "connect", down)
    def must_not_run(options):
        raise AssertionError("a suite ran although MLflow was down")

    monkeypatch.setattr(runner, "load_suite", lambda name: must_not_run)
    assert runner.main(["--suite", "router", "--no-write", "--mlflow"]) == 2
    assert "did not answer" in capsys.readouterr().err

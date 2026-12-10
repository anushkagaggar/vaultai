"""V7: tests for the eval harness itself (metrics, dataset checks, thresholds, runner).

These do NOT assert how good the router is; that is what `python -m evals.run` measures and
thresholds.yaml gates. They assert that the measuring tools are correct, so a number on the
scorecard can be trusted.
"""
from __future__ import annotations

import json

import pytest

from evals import metrics, report, run, thresholds
from evals.datasets import DatasetError, load_jsonl
from evals.suites import SuiteResult, load_suite, suite_names
from evals.suites import router as router_suite


# --------------------------------------------------------------------------- metrics

def test_accuracy():
    assert metrics.accuracy([True, True, False, False]) == 0.5
    assert metrics.accuracy([]) == 0.0


def test_per_class_and_macro_f1_hand_checked():
    # truth:  a a a b b c        predicted: a a b b b a
    y_true = ["a", "a", "a", "b", "b", "c"]
    y_pred = ["a", "a", "b", "b", "b", "a"]
    table = metrics.per_class(y_true, y_pred, ["a", "b", "c"])
    # a: tp=2, predicted 3, actual 3 -> p=2/3, r=2/3, f1=2/3
    assert table["a"]["precision"] == pytest.approx(2 / 3)
    assert table["a"]["recall"] == pytest.approx(2 / 3)
    # b: tp=2, predicted 3, actual 2 -> p=2/3, r=1, f1=0.8
    assert table["b"]["f1"] == pytest.approx(0.8)
    # c: never predicted -> 0 across the board, support 1
    assert table["c"] == {"precision": 0.0, "recall": 0.0, "f1": 0.0, "support": 1}
    assert metrics.macro_f1(table) == pytest.approx((2 / 3 + 0.8 + 0.0) / 3)


def test_macro_f1_ignores_classes_with_no_rows_by_default():
    table = metrics.per_class(["a", "a"], ["a", "a"], ["a", "b"])
    assert metrics.macro_f1(table) == 1.0
    assert metrics.macro_f1(table, only_supported=False) == 0.5


def test_per_class_rejects_length_mismatch():
    with pytest.raises(ValueError):
        metrics.per_class(["a"], [], ["a"])


def test_confusion_and_tags():
    grid = metrics.confusion(["a", "a", "b"], ["a", "b", "b"], ["a", "b"])
    assert grid == {"a": {"a": 1, "b": 1}, "b": {"a": 0, "b": 1}}
    by_tag = metrics.accuracy_by_tag([(["x", "y"], True), (["x"], False)])
    assert by_tag["x"] == {"accuracy": 0.5, "n": 2}
    assert by_tag["y"] == {"accuracy": 1.0, "n": 1}


# --------------------------------------------------------------------------- datasets

def test_load_jsonl_rejects_bad_files(tmp_path, monkeypatch):
    from evals import datasets
    monkeypatch.setattr(datasets, "DATASET_DIR", tmp_path)

    (tmp_path / "bad_json.jsonl").write_text('{"id": "1"}\nnot json\n', encoding="utf-8")
    with pytest.raises(DatasetError, match="bad_json.jsonl:2"):
        load_jsonl("bad_json")

    (tmp_path / "dup.jsonl").write_text('{"id": "1"}\n{"id": "1"}\n', encoding="utf-8")
    with pytest.raises(DatasetError, match="duplicate id"):
        load_jsonl("dup")

    (tmp_path / "label.jsonl").write_text('{"id": "1", "expected": "zzz"}\n', encoding="utf-8")
    with pytest.raises(DatasetError, match="expected"):
        load_jsonl("label", allowed_labels={"expected": {"a", "b"}})

    with pytest.raises(DatasetError, match="not found"):
        load_jsonl("missing")


def test_router_dataset_is_well_formed():
    rows = load_jsonl("router", required=("id", "text", "expected"), allowed_labels={"expected": set(router_suite.LABELS)})
    assert len(rows) >= 100
    assert all(isinstance(r["text"], str) and r.get("tags") for r in rows)
    # every plan type is represented, so per-class scores mean something
    assert {r["expected"] for r in rows} == set(router_suite.LABELS)
    for row in rows:
        if "expected_source" in row:
            assert row["expected_source"] in router_suite.SOURCES


# --------------------------------------------------------------------------- router suite

def test_router_suite_is_deterministic_and_consistent():
    first, second = router_suite.run(), router_suite.run()
    assert first.metrics == second.metrics
    assert first.failures == second.failures
    assert first.n == len(load_jsonl("router"))
    assert 0.0 < first.metrics["accuracy"] <= 1.0
    # accuracy and the failure list must describe the same rows
    assert first.metrics["accuracy"] == pytest.approx(1 - len(first.failures) / first.n)
    assert all(f["expected"] != f["got"] or f["expected_source"] for f in first.failures)


def test_router_suite_marks_a_wrong_label_as_failure(tmp_path, monkeypatch):
    from evals import datasets
    monkeypatch.setattr(datasets, "DATASET_DIR", tmp_path)
    rows = [
        {"id": "ok", "text": "help me with my budget", "expected": "budget", "tags": ["t"]},
        {"id": "bad", "text": "help me with my budget", "expected": "invest", "tags": ["t"]},
    ]
    (tmp_path / "router.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    result = router_suite.run()
    assert result.metrics["accuracy"] == 0.5
    assert [f["id"] for f in result.failures] == ["bad"]
    assert result.failures[0]["got"] == "budget"


# --------------------------------------------------------------------------- registry, thresholds, report, runner

def test_registry():
    assert "router" in suite_names()
    assert callable(load_suite("router"))
    with pytest.raises(KeyError, match="unknown suite"):
        load_suite("nope")


def _result(**metric_values) -> SuiteResult:
    return SuiteResult(name="router", n=10, metrics=metric_values)


def test_threshold_check():
    limits = {"router": {"accuracy": 0.9, "macro_f1": 0.8}}
    assert thresholds.check(_result(accuracy=0.95, macro_f1=0.8), limits) == []
    problems = thresholds.check(_result(accuracy=0.85, macro_f1=0.9), limits)
    assert len(problems) == 1 and "accuracy" in problems[0]
    assert "did not report" in thresholds.check(_result(accuracy=0.95), limits)[0]
    assert thresholds.check(_result(accuracy=0.0), {}) == []             # no entry = not gated
    assert thresholds.check(_result(accuracy=0.0), {"other": {"accuracy": 1}}) == []


def test_comment_only_thresholds_file_is_empty(tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "t.yaml"
    path.write_text("# nothing yet\n", encoding="utf-8")
    assert thresholds.load_thresholds(path) == {}
    path.write_text("router:\n  accuracy: 0.9\n", encoding="utf-8")
    assert thresholds.load_thresholds(path) == {"router": {"accuracy": 0.9}}


def test_report_renders_and_saves(tmp_path):
    result = router_suite.run()
    text = report.render_suite(result, gate_problems=["accuracy: too low"])
    assert "## router" in text and "**gate**: FAIL" in text and "Confusion" in text
    saved = report.write_results([result], out_dir=tmp_path)
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["suites"][0]["name"] == "router"
    assert data["suites"][0]["n"] == result.n


def test_runner_exit_codes(tmp_path, monkeypatch, capsys):
    pytest.importorskip("yaml")
    assert run.main(["--suite", "nope", "--no-write"]) == 2

    path = tmp_path / "t.yaml"
    monkeypatch.setattr(thresholds, "THRESHOLDS_PATH", path)

    path.write_text("router:\n  accuracy: 1.01\n", encoding="utf-8")     # impossible: must fail
    assert run.main(["--suite", "router", "--gate", "--no-write"]) == 1

    path.write_text("router:\n  accuracy: 0.0\n", encoding="utf-8")       # trivial: must pass
    assert run.main(["--suite", "router", "--gate", "--no-write"]) == 0

    assert run.main(["--suite", "router", "--no-write"]) == 0             # without --gate nothing can fail
    assert "VaultAI eval scorecard" in capsys.readouterr().out

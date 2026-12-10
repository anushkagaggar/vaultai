"""V8 training data and rung 3: normalisation, the test-set guard, de-duplication, the split, the CSV format, the
embed+LR predictor (tiny fixture model, fake embedder: no MiniLM download) and its eval suite. No network."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.core.categories import CATEGORIES
from app.ml import category_embed_lr
from evals.suites import all_suite_names, category_common, load_suite
from training.category import common, generate_synthetic, prepare_data


# ---------------------------------------------------------------- normalisation and the test-set guard
def test_normalize_ignores_case_punctuation_and_spacing():
    assert common.normalize("  Zomato -- DINNER!! ") == "zomato dinner"


def test_normalize_keeps_devanagari_vowel_signs_and_virama():
    assert common.normalize("स्कूल बैग।") == "स्कूल बैग"


def test_bag_key_ignores_word_order():
    assert common.bag_key("dinner, Zomato") == common.bag_key("Zomato dinner")


def test_every_test_row_has_a_key():
    keys = common.test_keys()
    assert common.bag_key("Zomato dinner") in keys
    assert len(keys) > 200


def test_label_guide_covers_exactly_the_categories():
    assert list(category_common.LABEL_GUIDE) == CATEGORIES


@pytest.mark.skipif(not common.SYNTHETIC_CSV.exists(), reason="synthetic.csv not generated yet")
def test_synthetic_file_has_valid_labels():
    assert common.read_rows(common.SYNTHETIC_CSV)       # raises on an unknown label


# ---------------------------------------------------------------- export scrubbing
@pytest.mark.parametrize("raw, clean", [
    ("paid rahul@okaxis for chai", "paid for chai"),
    ("recharge 98765 43210 jio", "recharge jio"),
    ("UPI ref 412345678901 Swiggy", "UPI ref Swiggy"),
    ("Rs 1500 groceries", "Rs 1500 groceries"),        # short numbers stay: amounts can matter
])
def test_scrub_removes_personal_details(raw, clean):
    assert prepare_data.scrub(raw) == clean


# ---------------------------------------------------------------- merge
def row(text, label, source="synthetic"):
    return {"text": text, "label": label, "source": source}


def test_merge_drops_test_rows_even_reordered():
    kept, dropped = prepare_data.merge([row("dinner zomato", "Food"), row("Haldiram namkeen", "Food")],
                                       {common.bag_key("Zomato dinner")})
    assert [r["text"] for r in kept] == ["Haldiram namkeen"]
    assert dropped["matches a test row"] == 1


def test_merge_removes_duplicates():
    kept, dropped = prepare_data.merge([row("Ola ride", "Transport"), row("ola  RIDE", "Transport")], set())
    assert len(kept) == 1 and dropped["duplicate"] == 1


def test_merge_trusted_source_wins_a_conflict():
    kept, dropped = prepare_data.merge(
        [row("Amazon Prime", "Shopping", "synthetic"), row("amazon prime", "Entertainment", "feedback")], set())
    assert [(r["label"], r["source"]) for r in kept] == [("Entertainment", "feedback")]
    assert dropped["label overruled by a more trusted source"] == 1


def test_merge_drops_a_conflict_inside_one_source():
    kept, dropped = prepare_data.merge([row("gift", "Shopping"), row("Gift", "Other")], set())
    assert kept == [] and dropped["same text, conflicting labels"] == 2


# ---------------------------------------------------------------- split
def test_split_is_stratified_disjoint_and_repeatable():
    rows = [row(f"{label} item {i}", label) for label in CATEGORIES for i in range(20)]
    train, val = prepare_data.split(rows)
    assert len(val) == 2 * len(CATEGORIES) and len(train) == 18 * len(CATEGORIES)
    assert not {r["text"] for r in train} & {r["text"] for r in val}
    assert {r["label"] for r in val} == set(CATEGORIES)
    assert prepare_data.split(list(reversed(rows))) == (train, val)       # input order does not matter


# ---------------------------------------------------------------- CSV format
def test_csv_round_trip_keeps_hindi(tmp_path):
    path = tmp_path / "rows.csv"
    common.write_rows(path, [row("दूध", "Food"), row("Uber", "Transport")])
    assert [(r["text"], r["label"]) for r in common.read_rows(path)] == [("दूध", "Food"), ("Uber", "Transport")]


def test_csv_rejects_an_unknown_label(tmp_path):
    path = tmp_path / "rows.csv"
    common.write_rows(path, [row("milk", "Groceries")])
    with pytest.raises(ValueError, match="line 2"):
        common.read_rows(path)


# ---------------------------------------------------------------- generator (no calls)
def test_generator_prompt_names_category_style_and_what_to_avoid():
    text = generate_synthetic._user("Health", "hinglish", 10, ["dawai"])
    assert "Health" in text and "Hinglish" in text and "- dawai" in text
    assert "Health:" in generate_synthetic._system()


def test_generator_dry_run_calls_nothing(capsys):
    assert generate_synthetic.main(["--dry-run"]) == 0
    assert "--- system ---" in capsys.readouterr().out


# ---------------------------------------------------------------- rung 3 predictor
def fake_embed(texts):
    """One dimension per category: 1.0 where the text contains that category's name."""
    return [[1.0 if label.lower() in text.lower() else 0.0 for label in CATEGORIES] for text in texts]


@pytest.fixture
def tiny_model(tmp_path):
    joblib = pytest.importorskip("joblib")
    from sklearn.linear_model import LogisticRegression

    texts = [f"{label} thing {i}" for label in CATEGORIES for i in range(3)]
    classifier = LogisticRegression(C=10, max_iter=1000).fit(fake_embed(texts), [t.split()[0] for t in texts])
    path = tmp_path / "model.joblib"
    joblib.dump({"version": "embed_lr.test", "classifier": classifier, "labels": list(CATEGORIES),
                 "trained_at": "2026-12-10T00:00:00+00:00", "n_train": len(texts), "params": {"C": 10}}, path)
    return path


def test_predict_returns_a_category_and_probability_per_text(tiny_model):
    model = category_embed_lr.load(tiny_model, embed=fake_embed)
    out = model.predict(["a Health thing", "an Entertainment ticket"])
    assert [label for label, _ in out] == ["Health", "Entertainment"]
    assert all(0.0 < p <= 1.0 for _, p in out)
    assert model.predict([]) == []


def test_load_refuses_a_model_with_another_label_list(tiny_model):
    import joblib
    bundle = joblib.load(tiny_model)
    bundle["labels"] = ["Food", "Other"]
    joblib.dump(bundle, tiny_model)
    with pytest.raises(ValueError, match="retrain"):
        category_embed_lr.load(tiny_model, embed=fake_embed)


def test_missing_model_says_how_to_train(tmp_path):
    with pytest.raises(category_embed_lr.ModelNotTrained, match="baseline_embed_lr"):
        category_embed_lr.load(tmp_path / "nope.joblib")


# ---------------------------------------------------------------- rung 3 suite
def test_rung3_suite_is_not_in_suite_all():
    assert "category_embed_lr" not in all_suite_names()
    assert "category_llm" in all_suite_names()


def test_rung3_suite_scores_with_the_shared_metrics(tiny_model, monkeypatch):
    model = category_embed_lr.load(tiny_model, embed=fake_embed)
    monkeypatch.setattr(category_embed_lr, "load", lambda *a, **k: model)
    result = load_suite("category_embed_lr")(SimpleNamespace())
    assert result.n == len(category_common.load_rows())
    assert {"accuracy", "macro_f1", "min_class_f1", "low_confidence_rate"} <= set(result.metrics)
    assert result.meta["method"] == "embed_lr.test"


def test_each_encoder_gets_its_own_artifact_folder():
    default = category_embed_lr.artifact_dir(category_embed_lr.ENCODER)
    other = category_embed_lr.artifact_dir("sentence-transformers/" + category_embed_lr.MULTILINGUAL)
    assert default == category_embed_lr.DEFAULT_PATH.parent
    assert other.parent == default.parent and other.name.startswith("embed_lr__") and "/" not in other.name


def test_the_default_encoder_reuses_the_apps_embedder():
    assert category_embed_lr.encoder_embed(category_embed_lr.ENCODER) is category_embed_lr.default_embed


# ---------------------------------------------------------------- hybrid threshold and suite
def test_threshold_table_counts_rows_sent_and_estimates_the_hybrid():
    from training.category import thresholds as b
    table = b.threshold_table([0.9, 0.9, 0.4, 0.4], [True, False, True, False], llm_accuracy=1.0, grid=(0.5,))
    assert table == [{"threshold": 0.5, "llm_share": 0.5, "kept_accuracy": 0.5, "hybrid_estimate": 0.75}]


def test_choose_threshold_takes_the_lowest_that_reaches_the_target():
    from training.category import thresholds as b
    table = [{"threshold": 0.4, "hybrid_estimate": 0.90}, {"threshold": 0.6, "hybrid_estimate": 0.94},
             {"threshold": 0.8, "hybrid_estimate": 0.96}]
    assert b.choose_threshold(table, target=0.93)["threshold"] == 0.6
    assert b.choose_threshold(table, target=0.99)["threshold"] == 0.8      # none passes: best estimate


def test_hybrid_sends_only_unsure_rows_to_the_llm(tiny_model, monkeypatch):
    import joblib
    bundle = joblib.load(tiny_model)
    bundle["threshold"] = 0.99                      # the tiny model is unsure of rows without a category name
    joblib.dump(bundle, tiny_model)
    model = category_embed_lr.load(tiny_model, embed=fake_embed)
    monkeypatch.setattr(category_embed_lr, "load", lambda *a, **k: model)
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.delenv("CATEGORY_HYBRID_THRESHOLD", raising=False)
    asked = []

    async def fake_classify(text):
        asked.append(text)
        return SimpleNamespace(category="Other", valid=True, raw="")
    from app.ml import category_llm
    monkeypatch.setattr(category_llm, "classify", fake_classify)

    result = load_suite("category_hybrid")(SimpleNamespace(llm_mode="live"))
    assert 0 < len(asked) <= result.n
    assert result.metrics["llm_share"] == pytest.approx(len(asked) / result.n)
    assert result.meta["threshold"] == 0.99 and result.meta["threshold_source"] == "model"
    assert "category_hybrid" not in all_suite_names()


def test_hybrid_refuses_to_record_over_the_llm_recordings():
    with pytest.raises(RuntimeError, match="category_llm"):
        load_suite("category_hybrid")(SimpleNamespace(llm_mode="record"))


# ---------------------------------------------------------------- rung 4
def test_finetune_script_label_list_is_the_apps():
    from training.category import train_finetune
    assert train_finetune.CATEGORIES == CATEGORIES


def test_finetune_macro_f1_matches_the_eval_definition():
    from evals import metrics
    from training.category import train_finetune
    y_true, y_pred = [0, 0, 1, 1, 2], [0, 1, 1, 1, 0]
    table = metrics.per_class(y_true, y_pred, [0, 1, 2, 3, 4, 5, 6])
    assert train_finetune.macro_f1(y_true, y_pred) == pytest.approx(metrics.macro_f1(table))


def test_finetune_config_has_every_setting_the_script_reads():
    from training.category import train_finetune
    config = train_finetune.load_config(train_finetune.HERE / "configs" / "finetune.yaml")
    assert {"base_model", "max_length", "epochs", "patience", "batch_size", "learning_rate", "weight_decay",
            "warmup_ratio", "class_weights", "seed"} <= set(config)


def test_missing_finetuned_model_says_how_to_train(tmp_path):
    from app.ml import category_finetuned
    with pytest.raises(category_finetuned.ModelNotTrained, match="train_finetune"):
        category_finetuned.load(tmp_path)


def test_hybrid_rejects_an_unknown_local_model(monkeypatch):
    monkeypatch.setenv("CATEGORY_HYBRID_LOCAL", "nope")
    with pytest.raises(RuntimeError, match="embed_lr, finetuned"):
        load_suite("category_hybrid")(SimpleNamespace(llm_mode="replay"))


# ---------------------------------------------------------------- publish_model.py (no network)
def _model_folder(tmp_path, **meta_overrides):
    from app.core.categories import CATEGORIES
    folder = tmp_path / "finetuned"
    folder.mkdir()
    meta = {"version": "finetuned.v1", "labels": list(CATEGORIES), "smoke_test": False, **meta_overrides}
    (folder / "vaultai.json").write_text(json.dumps(meta), encoding="utf-8")
    for name in ("config.json", "model.safetensors", "tokenizer.json"):
        (folder / name).write_text("x", encoding="utf-8")
    (folder / "finetuned.zip").write_text("x", encoding="utf-8")       # the Colab download is never uploaded
    return folder


def test_publish_lists_the_model_files_only(tmp_path):
    from training.category import publish_model
    files = publish_model.model_files(_model_folder(tmp_path))
    assert [p.name for p in files] == ["config.json", "model.safetensors", "tokenizer.json", "vaultai.json"]


@pytest.mark.parametrize("overrides, fragment", [
    ({"labels": ["Food", "Other"]}, "differ"),
    ({"smoke_test": True}, "smoke-test"),
])
def test_publish_refuses_a_wrong_model(tmp_path, overrides, fragment):
    from training.category import publish_model
    with pytest.raises(publish_model.PublishError, match=fragment):
        publish_model.model_files(_model_folder(tmp_path, **overrides))


def test_publish_refuses_an_untrained_folder(tmp_path):
    from training.category import publish_model
    with pytest.raises(publish_model.PublishError, match="vaultai.json"):
        publish_model.model_files(tmp_path)


def test_publish_never_uploads_to_a_public_repo():
    from types import SimpleNamespace

    from training.category import publish_model
    created = []

    class FakeApi:
        def create_repo(self, **kwargs):
            created.append(kwargs)

        def model_info(self, repo):
            return SimpleNamespace(private=False)

    with pytest.raises(publish_model.PublishError, match="PUBLIC"):
        publish_model.ensure_private_repo(FakeApi(), "someone/model")
    assert created[0]["private"] is True


def test_the_model_card_is_complete_and_has_no_personal_details():
    from training.category import publish_model
    card = publish_model.CARD.read_text(encoding="utf-8")
    assert card.startswith("---\n") and "base_model: sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2" in card
    for section in ("## Training data", "## Evaluation", "## Known weaknesses", "## Retraining"):
        assert section in card
    assert "@" not in card

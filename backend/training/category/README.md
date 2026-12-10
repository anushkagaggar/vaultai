# V8 category classifier: training

Goal: given an expense description ("Zomato dinner", "doodh wala", "बिजली बिल") pick one of the 7 categories in
`app/core/categories.py`. The V8 ladder tries the simplest method first and moves up only if needed:

| Rung | Method | Code | Scored by |
|---|---|---|---|
| 1 | keyword map | `app/ml/category_rules.py` | `python -m evals.run --suite category_keyword` |
| 2 | few-shot LLM | `app/ml/category_llm.py` | `python -m evals.run --suite category_llm --replay` |
| 3 | frozen MiniLM embeddings + logistic regression | `app/ml/category_embed_lr.py`, `baseline_embed_lr.py` here | `python -m evals.run --suite category_embed_lr` |
| 4 | fine-tuned multilingual MiniLM | `app/ml/category_finetuned.py`, `train_finetune.py` here | `python -m evals.run --suite category_finetuned` |
| hybrid | a local rung, LLM below a confidence threshold | `evals/suites/category_hybrid.py` | `python -m evals.run --suite category_hybrid --replay` (`CATEGORY_HYBRID_LOCAL=embed_lr\|finetuned`) |

Promotion rule: a local rung (3 or 4) replaces rung 2 if macro-F1 >= 0.92 and within 3 points of rung 2.

Result (2026-12-10): no local rung passed (best: rung 4, 90.6%). The app therefore asks the LLM first, the fine-tuned
model when the LLM fails, and the keyword map last (`app/ml/category_model.py`). See `MODEL_CARD.md` for the
fine-tuned model's data, scores and known weaknesses.

## The three data sets

- **Test**: `evals/datasets/category.jsonl`, 211 rows. Every rung is scored on it. Never trained on, never used to
  choose a setting. `prepare_data.py` drops any training row equal to a test row (case, punctuation and word order
  ignored).
- **Train**: what the model learns from.
- **Validation**: 10% of the training data held back to choose settings (here: `C`). Picking `C` on the test set
  would make the test score look better than the model really is.

## Steps (run from `backend/`)

1. `pip install -r requirements-train.txt`
2. `python -m training.category.generate_synthetic --dry-run` to read the prompt; then without `--dry-run`
   (about 15 minutes, needs `GROQ_API_KEY`). Writes `data/synthetic.csv`.
3. **Review** `data/synthetic.csv` in a spreadsheet: correct wrong labels, set `keep` to `n` for rows nobody would
   type. Wrong labels in training data teach the model wrong answers; this is the most valuable 30 minutes of V8.
4. Optional, your own data: `python -m training.category.prepare_data --export --email <your login email>` writes
   `data/private/export.csv` (git-ignored, long numbers and emails removed).
5. `python -m training.category.prepare_data`: merge, clean, de-duplicate, split. Prints rows per category.
6. `python -m training.category.baseline_embed_lr`: trains rung 3 and prints its test scorecard
   (`--encoder paraphrase-multilingual-MiniLM-L12-v2` for rung 3b).
7. Rung 4: `python -m training.category.train_finetune` (CPU, about 5 minutes) or `notebooks/category_finetune_colab.ipynb`
   on a free Colab GPU. Settings live in `configs/finetune.yaml`. Then `python -m evals.run --suite category_finetuned`.
8. Publish for the Space: `python -m training.category.publish_model --repo <hf-user>/vaultai-category --dry-run`, then
   with `HF_TOKEN` set to a **write** token, without `--dry-run`. The script creates the repo **private**,
   refuses a public one, uploads the model plus `MODEL_CARD.md` as its README in one commit, and prints the commit id.
   On the Space set `CATEGORY_MODEL_REPO`, `CATEGORY_MODEL_REVISION` (that commit) and `HF_TOKEN` (a separate
   **read-only** token) under Settings -> Variables and secrets.
9. Optional, before touching old rows: `python -m scripts.recategorize --email <your login email>` writes a dry-run
   report of how your existing expenses would be categorised (`data/private/recategorize_report.csv`). It runs in a
   read-only transaction and never changes the database.

## Where new training rows come from

Every time a user changes a suggested category (dashboard form, chat confirm card, bill review), the backend stores a
`category_feedback` row (`text`, `predicted`, `final`, `source` = form | bill). Step 4's export reads them, and a
correction wins over everything else for the same text. Retrain when a few hundred have collected, and score on the
same test set so the new number is comparable.

## Reading the rung 3 output

- **The C table**: train macro-F1 far above validation macro-F1 means the model memorises (overfits). The chosen C
  is the best validation score.
- **Per class / confusion matrix**: rows are the true category, columns what the model said. Large numbers off the
  diagonal show which categories get mixed up (expect Shopping vs Other, Health vs Other).
- **Accuracy by tag**: `hinglish` and `devanagari` are where an English-trained encoder is weakest.
- **low_confidence_rate** (suite only): rows whose best probability is under 0.5, the ones a later confidence
  threshold would hand to the fallback.

## Files

| Path | Committed | What |
|---|---|---|
| `data/synthetic.csv` | yes | reviewed synthetic rows |
| `data/private/` | no | your export, `train.csv`, `val.csv` |
| `artifacts/embed_lr*/` | no | `model.joblib`, `labels.json`, `metrics.json` |
| `artifacts/finetuned/` | no | transformers model, tokenizer, `vaultai.json` (labels, threshold, config, history) |
| `MODEL_CARD.md` | yes | the fine-tuned model's card; uploaded as the HF repo's README |
| `publish_model.py` | yes | upload to a private HF repo (step 8) |
| `data/private/recategorize_report.csv` | no | `scripts/recategorize.py` output (holds your descriptions) |

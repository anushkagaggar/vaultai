"""V8 rung 4: the fine-tuned encoder + classification head (training/category/train_finetune.py).

The model folder holds the transformers model, its tokenizer and vaultai.json (labels, threshold, training config and
history). Default folder training/category/artifacts/finetuned/ (git-ignored); override with CATEGORY_FINETUNED_PATH.
Same shape as the other rungs: predict(texts) -> [(category, probability)], plus .bundle, .version, .encoder, which
evals/suites/category_hybrid.py reads. Not wired into the app yet.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from app.core.categories import CATEGORIES

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "training" / "category" / "artifacts" / "finetuned"
MAX_LENGTH = 32


class ModelNotTrained(RuntimeError):
    pass


def model_dir() -> Path:
    return Path(os.getenv("CATEGORY_FINETUNED_PATH") or DEFAULT_DIR)


class FinetunedClassifier:
    def __init__(self, folder: Path):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        self.bundle = json.loads((folder / "vaultai.json").read_text(encoding="utf-8"))
        if list(self.bundle["labels"]) != list(CATEGORIES):
            raise ValueError(f"model labels {self.bundle['labels']} do not match app.core.categories.CATEGORIES; retrain")
        self.version = self.bundle.get("version", "finetuned")
        self.encoder = self.bundle.get("base_model", "?")
        self.max_length = int(self.bundle.get("config", {}).get("max_length", MAX_LENGTH))
        self._torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(folder)
        self.model = AutoModelForSequenceClassification.from_pretrained(folder).eval()
        # id2label from training, so a column is never mapped to the wrong category.
        self._columns = [self.model.config.id2label[i] for i in range(self.model.config.num_labels)]

    def predict(self, texts: list[str]) -> list[tuple[str, float]]:
        if not texts:
            return []
        torch = self._torch
        with torch.no_grad():
            batch = self.tokenizer(list(texts), padding=True, truncation=True, max_length=self.max_length,
                                   return_tensors="pt")
            probabilities = torch.softmax(self.model(**batch).logits, dim=-1)
        best = probabilities.max(dim=-1)
        return [(self._columns[int(i)], float(p)) for p, i in zip(best.values, best.indices)]


def load(folder: Optional[Path] = None) -> FinetunedClassifier:
    folder = Path(folder or model_dir())
    if not (folder / "vaultai.json").exists():
        raise ModelNotTrained(f"no rung 4 model in {folder}. Train it (training/category/train_finetune.py or the "
                              "Colab notebook) and unzip it there.")
    return FinetunedClassifier(folder)

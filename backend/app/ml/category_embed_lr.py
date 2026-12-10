"""V8 rung 3: frozen MiniLM sentence embeddings + logistic regression.

The encoder (all-MiniLM-L6-v2, the one app/rag/embedder.py already loads) is NOT trained: it turns each description into
384 numbers. Only a small logistic regression on top of those numbers is trained
(training/category/baseline_embed_lr.py), and saved with joblib as a dict:
    {"version", "classifier", "labels", "encoder", "trained_at", "params", "n_train"}

Used by evals/suites/category_embed_lr.py; not wired into the app yet (that is category_model.py, later). Needs
scikit-learn (requirements-train.txt) to load the classifier.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional, Sequence

from app.core.categories import CATEGORIES

ENCODER = "all-MiniLM-L6-v2"
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "training" / "category" / "artifacts" / "embed_lr" / "model.joblib"

Embed = Callable[[list[str]], Sequence[Sequence[float]]]


class ModelNotTrained(RuntimeError):
    pass


def model_path() -> Path:
    return Path(os.getenv("CATEGORY_EMBED_LR_PATH") or DEFAULT_PATH)


def default_embed(texts: list[str]):
    """The app's own embedder (normalised MiniLM vectors), imported late: loading it takes a few seconds."""
    from app.rag.embedder import embed_texts
    return embed_texts(texts)


class EmbedLRClassifier:
    def __init__(self, bundle: dict, embed: Optional[Embed] = None):
        if list(bundle["labels"]) != list(CATEGORIES):
            raise ValueError(f"model labels {bundle['labels']} do not match app.core.categories.CATEGORIES; retrain")
        self.bundle = bundle
        self.classifier = bundle["classifier"]
        self.version = bundle.get("version", "embed_lr")
        self._embed = embed or default_embed
        # classes_ come from training; map each probability column back to its category name.
        self._columns = [str(c) for c in self.classifier.classes_]

    def predict(self, texts: list[str]) -> list[tuple[str, float]]:
        """(category, probability of that category) per text, in order."""
        if not texts:
            return []
        probabilities = self.classifier.predict_proba(self._embed(list(texts)))
        out = []
        for row in probabilities:
            best = max(range(len(row)), key=lambda i: row[i])
            out.append((self._columns[best], float(row[best])))
        return out


def load(path: Optional[Path] = None, embed: Optional[Embed] = None) -> EmbedLRClassifier:
    path = Path(path or model_path())
    if not path.exists():
        raise ModelNotTrained(f"no rung 3 model at {path}. Train it: python -m training.category.baseline_embed_lr")
    import joblib
    return EmbedLRClassifier(joblib.load(path), embed)

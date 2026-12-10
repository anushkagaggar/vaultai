"""V8: the one place the app asks "which category is this expense?".

    from app.ml import category_model
    suggestion = await category_model.suggest("bijli ka bill")
    suggestion.category, suggestion.confidence, suggestion.source, suggestion.needs_review

Decided after the V8 ladder (plan.md, results table): no local model reached macro-F1 0.92, so the few-shot LLM
(rung 2, 96.3%) stays the PRIMARY, and the fine-tuned model (rung 4, 90.6%, local, ~15 ms, no quota) replaces the
keyword map (36.9%) as the FALLBACK when the LLM fails, times out or answers outside the 7 categories. The keyword
map is the last resort and never fails, so suggest() always returns a category.

Settings (environment, read on every call so tests and the Space can change them):
  CATEGORY_MODEL     primary:  llm (default) | finetuned | embed_lr | keyword
  CATEGORY_FALLBACK  fallback: finetuned (default) | embed_lr | keyword | llm
  CATEGORY_SHADOW    optional: a model computed AFTER answering, in the background, and only counted
                     (vaultai_category_shadow_total{shadow, agree}); its answer is never shown. Use it to watch how
                     often a candidate agrees with what users see before making it the primary.
  CATEGORY_REVIEW_THRESHOLD  a local model's answer below this probability is returned with needs_review=True
                     (default 0.5), so the UI can ask instead of silently filling the field.

Local models load lazily on first use (a few seconds) and once per process. A model that fails to load (not trained,
not downloaded) is remembered as unavailable until the process restarts, so each call does not retry the load.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from app.core.categories import DEFAULT_CATEGORY
from app.ml import category_llm, category_rules

logger = logging.getLogger("vaultai.category")

MODELS = ("llm", "finetuned", "embed_lr", "keyword")
DEFAULT_PRIMARY = "llm"
DEFAULT_FALLBACK = "finetuned"
DEFAULT_REVIEW_THRESHOLD = 0.5


@dataclass(frozen=True)
class Suggestion:
    category: str
    confidence: Optional[float]     # a local model's probability; None for the LLM and the keyword map
    source: str                     # the model that answered: one of MODELS
    needs_review: bool              # unsure answer: low probability, or the keyword map found no keyword
    fallback_reason: Optional[str] = None   # why the primary did not answer (no user text in it)

    def as_dict(self) -> dict:
        return {"category": self.category, "confidence": self.confidence, "source": self.source,
                "needs_review": self.needs_review, "fallback_reason": self.fallback_reason}


class ModelUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    primary: str
    fallback: str
    shadow: Optional[str]
    review_threshold: float


def config() -> Config:
    def pick(var: str, default: Optional[str]) -> Optional[str]:
        value = os.getenv(var, "").strip().lower() or default
        if value is not None and value not in MODELS:
            raise ValueError(f"{var}={value!r}: use one of {', '.join(MODELS)}")
        return value
    threshold = os.getenv("CATEGORY_REVIEW_THRESHOLD", "").strip()
    return Config(primary=pick("CATEGORY_MODEL", DEFAULT_PRIMARY), fallback=pick("CATEGORY_FALLBACK", DEFAULT_FALLBACK),
                  shadow=pick("CATEGORY_SHADOW", None),
                  review_threshold=float(threshold) if threshold else DEFAULT_REVIEW_THRESHOLD)


# ---------------------------------------------------------------- local models: lazy, once per process
def _load_finetuned():
    from app.ml import category_finetuned
    return category_finetuned.load()


def _load_embed_lr():
    from app.ml import category_embed_lr
    return category_embed_lr.load()


LOADERS: dict[str, Callable[[], object]] = {"finetuned": _load_finetuned, "embed_lr": _load_embed_lr}
_loaded: dict[str, object] = {}
_unavailable: dict[str, str] = {}
_lock = threading.Lock()


def local_model(name: str):
    """The loaded model, loading it on first use. Raises ModelUnavailable (remembered) if it cannot load."""
    with _lock:
        if name in _loaded:
            return _loaded[name]
        if name in _unavailable:
            raise ModelUnavailable(_unavailable[name])
        try:
            model = LOADERS[name]()
        except Exception as exc:            # not trained, not downloaded, missing package: all mean "not here"
            _unavailable[name] = f"{name} model unavailable: {type(exc).__name__}"
            logger.warning("category model %s could not load: %s", name, exc)
            raise ModelUnavailable(_unavailable[name]) from exc
        _loaded[name] = model
        return model


def reset() -> None:
    """Forget loaded and unavailable models (tests; or after downloading a model without a restart)."""
    with _lock:
        _loaded.clear()
        _unavailable.clear()


# ---------------------------------------------------------------- one model
async def _ask(name: str, text: str, review_threshold: float) -> Suggestion:
    if name == "llm":
        result = await category_llm.classify(text)
        if not result.valid:
            raise ModelUnavailable("llm reply was not one of the categories")
        return Suggestion(result.category, None, "llm", False)
    if name == "keyword":
        category, keyword = category_rules.classify(text)
        return Suggestion(category, None, "keyword", keyword is None)

    def predict():
        return local_model(name).predict([text])[0]
    category, probability = await asyncio.to_thread(predict)
    return Suggestion(category, round(probability, 4), name, probability < review_threshold)


async def ask(name: str, text: str) -> Suggestion:
    """One named model, with no fallback chain (reports and comparisons, e.g. scripts/recategorize.py). Raises if that
    model cannot answer (ModelUnavailable, LLMError). Not counted in the app's metrics."""
    if name not in MODELS:
        raise ValueError(f"unknown model {name!r}: use one of {', '.join(MODELS)}")
    return await _ask(name, " ".join((text or "").split()), config().review_threshold)


def _record(model: str, role: str, seconds: float) -> None:
    try:                                    # metrics must never break a suggestion
        from app.observability import metrics
        metrics.CATEGORY_SUGGESTIONS.labels(model=model, role=role).inc()
        metrics.CATEGORY_SECONDS.labels(model=model).observe(seconds)
    except Exception:
        logger.debug("category metrics failed", exc_info=True)


# ---------------------------------------------------------------- shadow
_shadow_tasks: set[asyncio.Task] = set()


async def _shadow(name: str, text: str, shown: str, review_threshold: float) -> None:
    try:
        result = await _ask(name, text, review_threshold)
        agree = "yes" if result.category == shown else "no"
    except Exception:
        agree = "error"
    try:
        from app.observability import metrics
        metrics.CATEGORY_SHADOW.labels(shadow=name, agree=agree).inc()
    except Exception:
        logger.debug("category shadow metric failed", exc_info=True)


def _start_shadow(name: str, text: str, shown: str, review_threshold: float) -> None:
    task = asyncio.create_task(_shadow(name, text, shown, review_threshold))
    _shadow_tasks.add(task)                 # keep a reference until it finishes, or it may be garbage-collected
    task.add_done_callback(_shadow_tasks.discard)


def suggest_dict(suggestion: Suggestion) -> dict:
    """The fields the API returns. fallback_reason stays server-side (logged), it is not for the user."""
    if suggestion.fallback_reason:
        logger.info("category suggestion from %s: %s", suggestion.source, suggestion.fallback_reason)
    data = suggestion.as_dict()
    data.pop("fallback_reason")
    return data


# ---------------------------------------------------------------- the entry point
async def suggest(text: str) -> Suggestion:
    """A category for one expense description. Never raises for a model failure: the keyword map answers last."""
    cfg = config()
    text = " ".join((text or "").split())
    if not text:
        return Suggestion(DEFAULT_CATEGORY, None, "keyword", True, "empty text")

    chain = list(dict.fromkeys([cfg.primary, cfg.fallback, "keyword"]))     # in order, no repeats
    reason = None
    for position, name in enumerate(chain):
        started = time.perf_counter()
        try:
            result = await _ask(name, text, cfg.review_threshold)
        except Exception as exc:            # LLMError, ModelUnavailable, a bug in one model: try the next one
            reason = reason or (str(exc) if isinstance(exc, ModelUnavailable) else f"{name}: {type(exc).__name__}")
            continue
        role = "primary" if position == 0 else ("last_resort" if name == "keyword" else "fallback")
        _record(name, role, time.perf_counter() - started)
        if reason:
            result = Suggestion(result.category, result.confidence, result.source, result.needs_review, reason)
        if cfg.shadow and cfg.shadow != name:
            _start_shadow(cfg.shadow, text, result.category, cfg.review_threshold)
        return result
    raise AssertionError("unreachable: the keyword map always answers")

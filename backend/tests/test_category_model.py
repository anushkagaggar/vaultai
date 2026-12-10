"""V8 app/ml/category_model.py: which model answers, the fallback chain, needs_review, shadow mode, settings.
Fake models only: no network, no model download."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.llm.gateway import LLMError
from app.ml import category_finetuned, category_llm, category_model
from app.observability import metrics

pytestmark = pytest.mark.asyncio


class FakeLocal:
    def __init__(self, label="Utilities", probability=0.9):
        self.label, self.probability, self.calls = label, probability, []

    def predict(self, texts):
        self.calls.extend(texts)
        return [(self.label, self.probability) for _ in texts]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for var in ("CATEGORY_MODEL", "CATEGORY_FALLBACK", "CATEGORY_SHADOW", "CATEGORY_REVIEW_THRESHOLD"):
        monkeypatch.delenv(var, raising=False)
    category_model.reset()
    yield
    category_model.reset()


def llm_answers(monkeypatch, category="Food", valid=True, error=None):
    calls = []

    async def classify(text):
        calls.append(text)
        if error:
            raise error
        return SimpleNamespace(category=category, valid=valid, raw="")
    monkeypatch.setattr(category_llm, "classify", classify)
    return calls


def local_models(monkeypatch, **models):
    """name=FakeLocal() makes a model available; name=None makes it fail to load."""
    def loader(model):
        def load():
            if model is None:
                raise category_finetuned.ModelNotTrained("not here")
            return model
        return load
    monkeypatch.setattr(category_model, "LOADERS", {name: loader(m) for name, m in models.items()})


def counter(metric, **labels) -> float:
    return metric.labels(**labels)._value.get()


async def test_default_primary_is_the_llm(monkeypatch):
    calls = llm_answers(monkeypatch, "Food")
    local_models(monkeypatch, finetuned=FakeLocal())
    before = counter(metrics.CATEGORY_SUGGESTIONS, model="llm", role="primary")
    result = await category_model.suggest("  Zomato   dinner ")
    assert (result.category, result.source, result.needs_review, result.fallback_reason) == ("Food", "llm", False, None)
    assert calls == ["Zomato dinner"]                       # whitespace collapsed before asking
    assert counter(metrics.CATEGORY_SUGGESTIONS, model="llm", role="primary") == before + 1


async def test_llm_failure_falls_back_to_the_finetuned_model(monkeypatch):
    llm_answers(monkeypatch, error=LLMError("timeout"))
    local = FakeLocal("Utilities", 0.93)
    local_models(monkeypatch, finetuned=local)
    result = await category_model.suggest("bijli ka bill")
    assert (result.category, result.source, result.confidence) == ("Utilities", "finetuned", 0.93)
    assert result.fallback_reason == "llm: LLMError" and not result.needs_review


async def test_an_llm_reply_outside_the_categories_also_falls_back(monkeypatch):
    llm_answers(monkeypatch, "Other", valid=False)
    local_models(monkeypatch, finetuned=FakeLocal("Health"))
    result = await category_model.suggest("dawai li")
    assert result.source == "finetuned" and "not one of the categories" in result.fallback_reason


async def test_no_model_available_ends_at_the_keyword_map(monkeypatch):
    llm_answers(monkeypatch, error=LLMError("down"))
    local_models(monkeypatch, finetuned=None)
    result = await category_model.suggest("Uber to airport")
    assert (result.category, result.source, result.needs_review) == ("Transport", "keyword", False)
    nothing = await category_model.suggest("something odd")
    assert (nothing.category, nothing.needs_review) == ("Other", True)   # no keyword: ask the user


async def test_a_model_that_cannot_load_is_not_retried(monkeypatch):
    llm_answers(monkeypatch, error=LLMError("down"))
    attempts = []

    def load():
        attempts.append(1)
        raise category_finetuned.ModelNotTrained("not here")
    monkeypatch.setattr(category_model, "LOADERS", {"finetuned": load})
    await category_model.suggest("a")
    await category_model.suggest("b")
    assert len(attempts) == 1


async def test_a_local_model_is_loaded_once(monkeypatch):
    monkeypatch.setenv("CATEGORY_MODEL", "finetuned")
    loads = []

    def load():
        loads.append(1)
        return FakeLocal()
    monkeypatch.setattr(category_model, "LOADERS", {"finetuned": load})
    for _ in range(3):
        assert (await category_model.suggest("electricity")).source == "finetuned"
    assert len(loads) == 1


async def test_low_probability_asks_for_review(monkeypatch):
    monkeypatch.setenv("CATEGORY_MODEL", "finetuned")
    monkeypatch.setenv("CATEGORY_REVIEW_THRESHOLD", "0.7")
    local_models(monkeypatch, finetuned=FakeLocal("Shopping", 0.55))
    result = await category_model.suggest("gift")
    assert result.needs_review and result.confidence == 0.55


async def test_shadow_is_counted_but_never_shown(monkeypatch):
    monkeypatch.setenv("CATEGORY_SHADOW", "finetuned")
    llm_answers(monkeypatch, "Food")
    shadow = FakeLocal("Shopping")
    local_models(monkeypatch, finetuned=shadow)
    before = counter(metrics.CATEGORY_SHADOW, shadow="finetuned", agree="no")
    result = await category_model.suggest("Haldiram namkeen")
    assert (result.category, result.source) == ("Food", "llm")
    await asyncio.gather(*category_model._shadow_tasks)
    assert shadow.calls == ["Haldiram namkeen"]
    assert counter(metrics.CATEGORY_SHADOW, shadow="finetuned", agree="no") == before + 1


async def test_shadow_failure_is_counted_as_error(monkeypatch):
    monkeypatch.setenv("CATEGORY_SHADOW", "finetuned")
    llm_answers(monkeypatch, "Food")
    local_models(monkeypatch, finetuned=None)
    before = counter(metrics.CATEGORY_SHADOW, shadow="finetuned", agree="error")
    await category_model.suggest("chai")
    await asyncio.gather(*category_model._shadow_tasks)
    assert counter(metrics.CATEGORY_SHADOW, shadow="finetuned", agree="error") == before + 1


async def test_empty_text_needs_no_model(monkeypatch):
    calls = llm_answers(monkeypatch)
    result = await category_model.suggest("   ")
    assert (result.category, result.needs_review, calls) == ("Other", True, [])


async def test_an_unknown_setting_is_an_error(monkeypatch):
    monkeypatch.setenv("CATEGORY_MODEL", "gpt")
    with pytest.raises(ValueError, match="CATEGORY_MODEL"):
        await category_model.suggest("x")


async def test_finetuned_model_folder_comes_from_the_hub_repo_when_set(monkeypatch, tmp_path):
    import huggingface_hub
    seen = {}

    def fake_download(repo_id, token, revision):
        seen.update(repo_id=repo_id, token=token, revision=revision)
        return str(tmp_path)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_download)
    monkeypatch.delenv("CATEGORY_FINETUNED_PATH", raising=False)
    monkeypatch.setenv("CATEGORY_MODEL_REPO", "someone/vaultai-category")
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    monkeypatch.delenv("CATEGORY_MODEL_REVISION", raising=False)
    assert category_finetuned.model_dir() == tmp_path
    assert seen == {"repo_id": "someone/vaultai-category", "token": "hf_test", "revision": None}


# ---------------------------------------------------------------- POST /expenses/suggest-category
async def test_suggest_category_requires_login():
    from test_bills_api import api
    async with api() as client:
        response = await client.post("/expenses/suggest-category", json={"text": "Zomato"})
    assert response.status_code in (401, 403)


async def test_suggest_category_answers_and_hides_the_fallback_reason(monkeypatch):
    from test_bills_api import api, new_user
    llm_answers(monkeypatch, error=LLMError("down"))
    local_models(monkeypatch, finetuned=FakeLocal("Utilities", 0.8765))
    async with api() as client:
        headers = await new_user(client)
        response = await client.post("/expenses/suggest-category", json={"text": "  bijli ka bill "}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"category": "Utilities", "confidence": 0.8765, "source": "finetuned",
                               "needs_review": False}


@pytest.mark.parametrize("body", [{}, {"text": ""}, {"text": "   "}, {"text": "x" * 256}, {"text": 5}])
async def test_suggest_category_validates_its_input(body):
    from test_bills_api import api, new_user
    async with api() as client:
        headers = await new_user(client)
        response = await client.post("/expenses/suggest-category", json=body, headers=headers)
    assert response.status_code == 422


# ---------------------------------------------------------------- POST /expenses records form overrides
async def _create_and_read_feedback(expenses: list[dict]):
    from sqlalchemy import select

    from app.models.bill import CategoryFeedback
    from test_bills_api import api, db_session, new_user
    async with api() as client:
        headers = await new_user(client)
        me = (await client.get("/me", headers=headers)).json()["id"]
        responses = [await client.post("/expenses/", json=body, headers=headers) for body in expenses]
    async with db_session() as session:
        rows = (await session.execute(select(CategoryFeedback).where(CategoryFeedback.user_id == me)
                                      .order_by(CategoryFeedback.id))).scalars().all()
    return responses, [(r.text, r.predicted, r.final, r.source, r.bill_id) for r in rows]


async def test_an_overridden_suggestion_is_recorded_for_the_next_fine_tune():
    responses, rows = await _create_and_read_feedback([
        {"amount": 450, "category": "Entertainment", "description": " Zomato party ", "predicted_category": "food"},
    ])
    assert responses[0].status_code == 201, responses[0].text
    assert "predicted_category" not in responses[0].json()          # never stored on the expense itself
    assert responses[0].json()["category"] == "entertainment"
    assert rows == [("Zomato party", "Food", "Entertainment", "form", None)]


async def test_kept_missing_or_unusable_suggestions_record_nothing():
    responses, rows = await _create_and_read_feedback([
        {"amount": 100, "category": "Food", "description": "Swiggy", "predicted_category": "FOOD"},      # kept
        {"amount": 100, "category": "Food", "description": "Swiggy"},                                     # no suggestion
        {"amount": 100, "category": "Food", "description": "Swiggy", "predicted_category": "   "},        # blank
        {"amount": 100, "category": "Food", "description": "Swiggy", "predicted_category": "Groceries"},  # not one of 7
        {"amount": 100, "category": "Food", "predicted_category": "Shopping"},                            # no text
    ])
    assert [r.status_code for r in responses] == [201] * 5, [r.text for r in responses]
    assert rows == []


async def test_an_overlong_suggestion_is_rejected():
    responses, _ = await _create_and_read_feedback([
        {"amount": 100, "category": "Food", "description": "Swiggy", "predicted_category": "x" * 101},
    ])
    assert responses[0].status_code == 422

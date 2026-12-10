"""V5 bill scanner, part 2: the /bills API (upload, review, confirm, privacy, limits).

The LLM extractor is replaced by a fake. The real file reading, database layer, auth, rate
limiter and background processing all run.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from prometheus_client import REGISTRY
from sqlalchemy import select

from app.database import get_db
from app.main import app
from app.models.bill import BillUpload, CategoryFeedback
from app.models.expense import Expense
from app.routes import bills as bills_route
from app.schemas.bill import ExtractedBill
from app.services import bill_reader
from app.services.bill_extractor import ExtractionFailed, build_draft
from test_bills_text import make_image, make_pdf          # pytest puts tests/ on sys.path, so this is the same module it collects

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def sample(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def unique_pdf(pages: int = 1) -> bytes:
    """A PDF with a text layer, different every call (so duplicate detection does not interfere)."""
    marker = uuid.uuid4().hex
    lines = [f"Cafe Test {marker}", "Burger 300.00", "Fries 150.00", "TOTAL 450.00 rupees only", "Date 20/11/2026"]
    return make_pdf([lines] * pages)


def good_draft():
    extracted = ExtractedBill(
        merchant="Cafe Test", bill_date=date.today(), currency="INR", total=450,
        items=[{"description": "Burger", "amount": 300, "category": "Food"},
               {"description": "Fries", "amount": 150, "category": "Food"}],
    )
    return build_draft(extracted, date.today(), source="pdf_text")


async def extract_ok(content, today=None):
    return good_draft()


@pytest.fixture(autouse=True)
def _no_real_category_model(monkeypatch):
    """Upload processing may ask the V8 category model; never a real one in these tests."""
    from app.ml import category_model

    async def unexpected(text):
        raise AssertionError(f"category_model.suggest called for {text!r}")

    monkeypatch.setattr(category_model, "suggest", unexpected)


@pytest.fixture(autouse=True)
def _fake_llm(monkeypatch):
    """Default for every test: the AI call succeeds, and a text PDF is never turned into pictures."""
    monkeypatch.setattr(bills_route, "extract_bill", extract_ok)

    def no_rendering(content):
        raise AssertionError("a PDF with a text layer must not be rendered to images")

    monkeypatch.setattr(bill_reader, "_render_pdf_pages", no_rendering)


@asynccontextmanager
async def api():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@asynccontextmanager
async def db_session():
    """A database session from the same override the app uses in tests."""
    generator = app.dependency_overrides[get_db]()
    session = await generator.__anext__()
    try:
        yield session
    finally:
        await generator.aclose()


async def new_user(client: httpx.AsyncClient) -> dict:
    email = f"{uuid.uuid4().hex[:10]}@test.com"
    response = await client.post("/auth/register", json={"email": email, "password": "Test12345"})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def upload(client, headers, content: bytes, name: str = "bill.pdf", ctype: str = "application/pdf"):
    return await client.post("/bills/upload", files={"file": (name, content, ctype)}, headers=headers)


async def ready_bill(client, headers) -> dict:
    response = await upload(client, headers, unique_pdf())
    assert response.status_code == 202, response.text
    detail = (await client.get(f"/bills/{response.json()['id']}", headers=headers)).json()
    assert detail["status"] == "ready", detail
    return detail


def confirm_body(**overrides) -> dict:
    body = {"expenses": [
        {"amount": 300, "category": "Food", "description": "Burger", "expense_date": "2026-11-20", "predicted_category": "Food"},
        {"amount": 150, "category": "Food", "description": "Fries", "predicted_category": "Food"},
    ]}
    body.update(overrides)
    return body


# ---------------------------------------------------------------------------
# Auth and upload validation
# ---------------------------------------------------------------------------

async def test_every_bill_route_requires_login():
    async with api() as client:
        responses = [
            await client.post("/bills/upload", files={"file": ("b.pdf", unique_pdf(), "application/pdf")}),
            await client.get("/bills"),
            await client.get("/bills/1"),
            await client.post("/bills/1/confirm", json=confirm_body()),
            await client.delete("/bills/1"),
        ]

    assert all(r.status_code in (401, 403) for r in responses), [r.status_code for r in responses]


async def test_empty_file_is_rejected():
    async with api() as client:
        headers = await new_user(client)
        response = await upload(client, headers, b"")

    assert response.status_code == 400 and "empty" in response.json()["detail"]


@pytest.mark.parametrize("content, name, ctype", [
    (b"just some text", "bill.txt", "text/plain"),
    (b"<html><script>alert(1)</script></html>", "bill.pdf", "application/pdf"),   # lying about its type
    (b"GIF89a" + b"\x00" * 50, "bill.gif", "image/gif"),
    (b"MZ" + b"\x00" * 50, "bill.exe", "application/octet-stream"),
])
async def test_unsupported_content_is_rejected_by_its_bytes_not_its_label(content, name, ctype):
    async with api() as client:
        headers = await new_user(client)
        response = await upload(client, headers, content, name, ctype)

    assert response.status_code == 415 and "PDF, JPG, PNG or WEBP" in response.json()["detail"]


async def test_oversized_files_are_rejected(monkeypatch):
    monkeypatch.setattr(bills_route, "MAX_UPLOAD_BYTES", 200)
    async with api() as client:
        headers = await new_user(client)
        response = await upload(client, headers, unique_pdf())

    assert response.status_code == 413


async def test_unknown_bill_ids_return_404():
    async with api() as client:
        headers = await new_user(client)
        responses = [
            await client.get("/bills/999999", headers=headers),
            await client.post("/bills/999999/confirm", json=confirm_body(), headers=headers),
            await client.delete("/bills/999999", headers=headers),
        ]

    assert [r.status_code for r in responses] == [404, 404, 404]


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------

async def test_upload_returns_at_once_then_the_draft_becomes_ready():
    before = sample("vaultai_bills_total", outcome="ready", source="pdf_text")
    async with api() as client:
        headers = await new_user(client)

        response = await upload(client, headers, unique_pdf(), name="Cafe receipt.pdf")
        assert response.status_code == 202
        started = response.json()
        assert started["status"] == "processing" and started["draft"] is None and started["duplicate"] is False

        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "ready" and detail["error"] is None
    assert detail["original_filename"] == "Cafe receipt.pdf" and detail["content_type"] == "application/pdf"
    assert detail["source"] == "pdf_text" and detail["page_count"] == 1
    draft = detail["draft"]
    assert draft["merchant"] == "Cafe Test" and draft["total"] == 450
    assert [(i["description"], i["amount"]) for i in draft["items"]] == [("Burger", 300), ("Fries", 150)]
    assert sample("vaultai_bills_total", outcome="ready", source="pdf_text") == before + 1


async def test_the_uploaded_filename_is_sanitised():
    async with api() as client:
        headers = await new_user(client)
        response = await upload(client, headers, unique_pdf(), name="../../etc/passwd\x00.pdf")

    name = response.json()["original_filename"]
    assert "/" not in name and "\\" not in name and "\x00" not in name and ".." not in name


async def test_the_original_file_is_never_stored():
    """Only the hash is kept; the bytes live in memory while processing."""
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)

    async with db_session() as session:
        row = await session.get(BillUpload, bill["id"])

    assert len(row.file_hash) == 64
    columns = {c.name for c in BillUpload.__table__.columns}
    assert not ({"content", "file", "data", "blob", "path", "image", "text", "ocr_text"} & columns)


async def test_list_shows_only_my_bills_newest_first():
    async with api() as client:
        mine, theirs = await new_user(client), await new_user(client)
        first = (await upload(client, mine, unique_pdf())).json()["id"]
        second = (await upload(client, mine, unique_pdf())).json()["id"]
        await upload(client, theirs, unique_pdf())

        listing = (await client.get("/bills", headers=mine)).json()

    assert [b["id"] for b in listing] == [second, first]


# ---------------------------------------------------------------------------
# Failures are stored, explained, and never leak internals
# ---------------------------------------------------------------------------

async def test_a_pdf_over_the_page_limit_ends_as_a_friendly_failure():
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, unique_pdf(pages=bill_reader.MAX_PAGES + 1))).json()
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "failed" and "pages" in detail["error"] and detail["draft"] is None


async def test_a_corrupt_pdf_ends_as_a_friendly_failure():
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, b"%PDF-1.4 definitely not a real pdf")).json()
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "failed" and "PDF" in detail["error"]


async def test_an_llm_failure_is_reported_and_counted(monkeypatch):
    async def failing(content, today=None):
        raise ExtractionFailed("The AI service could not analyse it right now.")

    monkeypatch.setattr(bills_route, "extract_bill", failing)
    before = sample("vaultai_bills_total", outcome="failed", source="pdf_text")
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, unique_pdf())).json()
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "failed" and "AI service" in detail["error"]
    assert sample("vaultai_bills_total", outcome="failed", source="pdf_text") == before + 1


async def test_unexpected_crashes_never_leak_internal_details(monkeypatch):
    async def crash(content, today=None):
        raise RuntimeError("secret internal detail: db password is hunter2")

    monkeypatch.setattr(bills_route, "extract_bill", crash)
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, unique_pdf())).json()
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "failed"
    assert detail["error"] == bills_route.GENERIC_FAILURE
    assert "hunter2" not in str(detail)


# ---------------------------------------------------------------------------
# Photos and scans are read by the vision model
# ---------------------------------------------------------------------------

async def test_a_photo_is_sent_to_the_model_as_a_picture_and_counted_as_vision(monkeypatch):
    seen = {}

    async def recording(content, today=None):
        seen["content"] = content
        return good_draft().model_copy(update={"source": "vision"})

    monkeypatch.setattr(bills_route, "extract_bill", recording)
    before = sample("vaultai_bills_total", outcome="ready", source="vision")
    async with api() as client:
        headers = await new_user(client)
        started = await upload(client, headers, make_image("JPEG", text=f"TOTAL {uuid.uuid4().int % 1000}"),
                               name="photo.jpg", ctype="image/jpeg")
        detail = (await client.get(f"/bills/{started.json()['id']}", headers=headers)).json()

    assert started.status_code == 202 and detail["status"] == "ready"
    assert detail["source"] == "vision" and detail["page_count"] == 1
    assert seen["content"].source == "vision" and len(seen["content"].images) == 1 and seen["content"].text == ""
    assert seen["content"].images[0].startswith("data:image/jpeg;base64,")
    assert sample("vaultai_bills_total", outcome="ready", source="vision") == before + 1


async def test_a_scanned_pdf_is_rendered_and_sent_as_pictures(monkeypatch):
    from PIL import Image

    seen = {}

    async def recording(content, today=None):
        seen["content"] = content
        return good_draft()

    monkeypatch.setattr(bills_route, "extract_bill", recording)
    monkeypatch.setattr(bill_reader, "_render_pdf_pages", lambda content: [Image.new("RGB", (600, 800), "white")] * 2)
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, make_pdf([[f"{uuid.uuid4().hex}"[:3]], []]))).json()    # text too short to count
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "ready" and detail["source"] == "vision" and detail["page_count"] == 2
    assert len(seen["content"].images) == 2


async def test_a_failed_photo_is_counted_under_vision(monkeypatch):
    async def failing(content, today=None):
        raise ExtractionFailed("The AI service could not analyse this bill right now.")

    monkeypatch.setattr(bills_route, "extract_bill", failing)
    before = sample("vaultai_bills_total", outcome="failed", source="vision")
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, make_image("PNG", text=f"TOTAL {uuid.uuid4().int % 1000}"),
                                name="p.png", ctype="image/png")).json()
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "failed" and "AI service" in detail["error"]
    assert sample("vaultai_bills_total", outcome="failed", source="vision") == before + 1


async def test_a_broken_image_fails_before_any_ai_call(monkeypatch):
    async def must_not_run(content, today=None):
        raise AssertionError("the AI must not be called for a file that cannot be decoded")

    monkeypatch.setattr(bills_route, "extract_bill", must_not_run)
    async with api() as client:
        headers = await new_user(client)
        started = (await upload(client, headers, bytes([0xFF, 0xD8, 0xFF, 0xE0]) + uuid.uuid4().bytes, name="x.jpg", ctype="image/jpeg")).json()
        detail = (await client.get(f"/bills/{started['id']}", headers=headers)).json()

    assert detail["status"] == "failed" and "could not be read" in detail["error"]


# ---------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------

async def test_uploading_the_same_bill_again_returns_the_existing_one():
    content = unique_pdf()
    async with api() as client:
        headers = await new_user(client)
        first = await upload(client, headers, content)
        again = await upload(client, headers, content, name="renamed.pdf")
        listing = (await client.get("/bills", headers=headers)).json()

    assert first.status_code == 202 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"] and again.json()["duplicate"] is True
    assert len(listing) == 1


async def test_a_failed_bill_can_be_retried_by_uploading_it_again(monkeypatch):
    content = unique_pdf()

    async def failing(content, today=None):
        raise ExtractionFailed("temporary outage")

    async with api() as client:
        headers = await new_user(client)
        monkeypatch.setattr(bills_route, "extract_bill", failing)
        first = (await upload(client, headers, content)).json()
        assert (await client.get(f"/bills/{first['id']}", headers=headers)).json()["status"] == "failed"

        monkeypatch.setattr(bills_route, "extract_bill", extract_ok)         # the outage is over
        retry = await upload(client, headers, content)
        detail = (await client.get(f"/bills/{retry.json()['id']}", headers=headers)).json()
        listing = (await client.get("/bills", headers=headers)).json()

    assert retry.status_code == 202 and retry.json()["duplicate"] is False
    assert detail["status"] == "ready"
    assert len(listing) == 1                                                 # the failed row was replaced


async def test_the_same_file_from_two_users_makes_two_separate_bills():
    content = unique_pdf()
    async with api() as client:
        a, b = await new_user(client), await new_user(client)
        first = (await upload(client, a, content)).json()
        second = await upload(client, b, content)

    assert second.status_code == 202 and second.json()["id"] != first["id"]


# ---------------------------------------------------------------------------
# Privacy: other users can never see or touch my bills
# ---------------------------------------------------------------------------

async def test_other_users_get_404_for_every_action():
    async with api() as client:
        owner, intruder = await new_user(client), await new_user(client)
        bill = await ready_bill(client, owner)
        bill_url = f"/bills/{bill['id']}"

        responses = [
            await client.get(bill_url, headers=intruder),
            await client.post(f"{bill_url}/confirm", json=confirm_body(), headers=intruder),
            await client.delete(bill_url, headers=intruder),
        ]
        still_there = await client.get(bill_url, headers=owner)

    assert [r.status_code for r in responses] == [404, 404, 404]
    assert still_there.status_code == 200 and still_there.json()["status"] == "ready"


# ---------------------------------------------------------------------------
# Confirm
# ---------------------------------------------------------------------------

async def test_confirm_creates_the_expenses_and_closes_the_bill():
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)

        response = await client.post(f"/bills/{bill['id']}/confirm", json=confirm_body(), headers=headers)
        expenses = (await client.get("/expenses/", headers=headers)).json()
        detail = (await client.get(f"/bills/{bill['id']}", headers=headers)).json()

    assert response.status_code == 200 and response.json()["created"] == 2
    assert sorted(response.json()["expense_ids"]) == sorted(e["id"] for e in expenses)

    by_description = {e["description"]: e for e in expenses}
    burger = by_description["Burger"]
    assert burger["amount"] == 300 and burger["category"] == "food"            # stored lower-case, like manual entry
    assert burger["expense_date"] == "2026-11-20"
    assert burger["extra_data"] == {"source": "bill", "bill_id": bill["id"], "merchant": "Cafe Test"}
    assert by_description["Fries"]["expense_date"] == date.today().isoformat()  # no date given -> today
    assert detail["status"] == "confirmed"


async def test_category_corrections_are_recorded_for_the_future_classifier():
    body = {"expenses": [
        {"amount": 300, "category": "Entertainment", "description": "Burger", "predicted_category": "Food"},   # changed
        {"amount": 150, "category": "FOOD", "description": "Fries", "predicted_category": "food"},             # same, other case
        {"amount": 20, "category": "Health", "description": "Mint"},                                           # no prediction
    ]}
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)
        me = (await client.get("/me", headers=headers)).json()["id"]
        await client.post(f"/bills/{bill['id']}/confirm", json=body, headers=headers)

    async with db_session() as session:
        rows = (await session.execute(select(CategoryFeedback).where(CategoryFeedback.user_id == me))).scalars().all()

    assert [(r.text, r.predicted, r.final, r.source, r.bill_id) for r in rows] == [
        ("Burger", "Food", "Entertainment", "bill", bill["id"])
    ]


async def test_confirming_twice_is_refused_and_creates_nothing_extra():
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)
        await client.post(f"/bills/{bill['id']}/confirm", json=confirm_body(), headers=headers)

        second = await client.post(f"/bills/{bill['id']}/confirm", json=confirm_body(), headers=headers)
        expenses = (await client.get("/expenses/", headers=headers)).json()

    assert second.status_code == 409 and len(expenses) == 2


async def test_a_bill_that_is_not_ready_cannot_be_confirmed(monkeypatch):
    async def failing(content, today=None):
        raise ExtractionFailed("nope")

    monkeypatch.setattr(bills_route, "extract_bill", failing)
    async with api() as client:
        headers = await new_user(client)
        bill = (await upload(client, headers, unique_pdf())).json()

        response = await client.post(f"/bills/{bill['id']}/confirm", json=confirm_body(), headers=headers)
        expenses = (await client.get("/expenses/", headers=headers)).json()

    assert response.status_code == 409 and expenses == []


@pytest.mark.parametrize("body", [
    {"expenses": []},
    {"expenses": [{"amount": 0, "category": "Food"}]},
    {"expenses": [{"amount": -5, "category": "Food"}]},
    {"expenses": [{"amount": 10, "category": ""}]},
    {"expenses": [{"amount": 10, "category": "   "}]},
    {"expenses": [{"amount": "lots", "category": "Food"}]},
    {"expenses": [{"amount": 1e12, "category": "Food"}]},
    {"expenses": [{"amount": 10, "category": "x" * 101}]},
    {"expenses": [{"amount": 10, "category": "Food"}] * 101},
    {},
])
async def test_invalid_confirm_bodies_are_rejected_and_save_nothing(body):
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)

        response = await client.post(f"/bills/{bill['id']}/confirm", json=body, headers=headers)
        expenses = (await client.get("/expenses/", headers=headers)).json()
        detail = (await client.get(f"/bills/{bill['id']}", headers=headers)).json()

    assert response.status_code == 422 and expenses == [] and detail["status"] == "ready"


async def test_confirm_is_all_or_nothing(monkeypatch):
    """If saving fails part way, no expense is created and the bill stays ready."""
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)
        me = (await client.get("/me", headers=headers)).json()["id"]

        async def boom(self):
            raise RuntimeError("database went away")

        with monkeypatch.context() as patch:                       # the patch ends with this block only
            patch.setattr("sqlalchemy.ext.asyncio.AsyncSession.commit", boom)
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as quiet:
                response = await quiet.post(f"/bills/{bill['id']}/confirm", json=confirm_body(), headers=headers)

        expenses = (await client.get("/expenses/", headers=headers)).json()
        detail = (await client.get(f"/bills/{bill['id']}", headers=headers)).json()

    assert response.status_code == 500 and expenses == [] and detail["status"] == "ready"
    async with db_session() as session:
        leftovers = (await session.execute(select(Expense).where(Expense.user_id == me))).scalars().all()
    assert leftovers == []


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

async def test_delete_removes_the_bill_but_keeps_confirmed_expenses():
    async with api() as client:
        headers = await new_user(client)
        bill = await ready_bill(client, headers)
        await client.post(f"/bills/{bill['id']}/confirm", json=confirm_body(), headers=headers)

        deleted = await client.delete(f"/bills/{bill['id']}", headers=headers)
        gone = await client.get(f"/bills/{bill['id']}", headers=headers)
        expenses = (await client.get("/expenses/", headers=headers)).json()

    assert deleted.status_code == 204 and gone.status_code == 404
    assert len(expenses) == 2                                                  # money you recorded stays recorded


# ---------------------------------------------------------------------------
# Stuck processing, rate limiting
# ---------------------------------------------------------------------------

async def test_a_bill_stuck_in_processing_is_failed_after_two_minutes():
    async with api() as client:
        headers = await new_user(client)
        me = (await client.get("/me", headers=headers)).json()["id"]
        old = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
        fresh = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=5)
        async with db_session() as session:
            session.add(BillUpload(user_id=me, status="processing", original_filename="old.pdf", file_hash="a" * 64,
                                   content_type="application/pdf", updated_at=old))
            session.add(BillUpload(user_id=me, status="processing", original_filename="new.pdf", file_hash="b" * 64,
                                   content_type="application/pdf", updated_at=fresh))
            await session.commit()

        listing = {b["original_filename"]: b for b in (await client.get("/bills", headers=headers)).json()}

    assert listing["old.pdf"]["status"] == "failed" and "too long" in listing["old.pdf"]["error"]
    assert listing["new.pdf"]["status"] == "processing"                         # still within its two minutes


async def test_uploads_are_rate_limited_per_user_ip():
    async with api() as client:
        headers = await new_user(client)
        codes = [(await upload(client, headers, unique_pdf())).status_code for _ in range(6)]

    assert codes[:5] == [202] * 5 and codes[5] == 429


# ---------------------------------------------------------------------------
# Schema registration (protects Alembic autogenerate)
# ---------------------------------------------------------------------------

async def test_every_table_is_registered_so_autogenerate_cannot_propose_dropping_one():
    import app.models  # noqa: F401  (this is exactly what alembic/env.py imports)
    from app.models.base import Base

    assert {"users", "expenses", "insights", "insight_executions", "plans", "rag_documents",
            "bill_uploads", "category_feedback"} <= set(Base.metadata.tables)


# ---------------------------------------------------------------------------
# V8: the upload fills in categories the bill model left out
# ---------------------------------------------------------------------------

def _draft_with_an_unknown_category():
    return build_draft(ExtractedBill(
        merchant="Cafe Test", bill_date=date.today(), currency="INR", total=450,
        items=[{"description": "Burger", "amount": 300, "category": "Food"},
               {"description": "Masala chai", "amount": 150, "category": "Beverages"}],
    ), date.today(), source="pdf_text")


async def test_upload_fills_in_a_category_the_bill_model_left_out(monkeypatch):
    from app.ml import category_model

    async def extract(content, today=None):
        return _draft_with_an_unknown_category()

    async def suggest(text):
        assert text == "Masala chai"
        return category_model.Suggestion("Food", 0.9, "finetuned", False)

    monkeypatch.setattr(bills_route, "extract_bill", extract)
    monkeypatch.setattr(category_model, "suggest", suggest)
    async with api() as client:
        headers = await new_user(client)
        detail = await ready_bill(client, headers)

    assert [(i["category"], i["category_source"], i["needs_review"]) for i in detail["draft"]["items"]] == [
        ("Food", "extractor", False), ("Food", "finetuned", False)]


async def test_a_failing_category_fill_in_still_gives_a_ready_bill(monkeypatch):
    async def extract(content, today=None):
        return _draft_with_an_unknown_category()

    monkeypatch.setattr(bills_route, "extract_bill", extract)    # the autouse guard makes suggest() raise
    async with api() as client:
        headers = await new_user(client)
        detail = await ready_bill(client, headers)

    assert [(i["category"], i["needs_review"]) for i in detail["draft"]["items"]] == [("Food", False), ("Other", True)]

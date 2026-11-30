"""Tests for app/observability/request_id.py and its wiring (no network, no database)."""
from __future__ import annotations

import asyncio
import logging
import re

import httpx
import pytest
from fastapi import BackgroundTasks, FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.middleware.errors import generic_exception_handler, http_exception_handler
from app.observability import request_id as rid
from app.observability.request_id import HEADER_NAME, RequestIdMiddleware

pytestmark = pytest.mark.asyncio

HEX32 = re.compile(r"^[0-9a-f]{32}$")
logger = logging.getLogger("vaultai.test_request_id")


@pytest.fixture(autouse=True)
def _logging_hook():
    rid.install_request_id_logging()


def make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, generic_exception_handler)

    @app.get("/ping")
    async def ping():
        logger.info("inside ping")
        return {"request_id": rid.get_request_id()}

    @app.get("/slow/{name}")
    async def slow(name: str):
        await asyncio.sleep(0.05)               # lets concurrent requests interleave
        logger.info("slow finished %s", name)
        return {"request_id": rid.get_request_id()}

    @app.get("/boom")
    async def boom():
        raise RuntimeError("kaboom")

    @app.get("/missing")
    async def missing():
        raise StarletteHTTPException(status_code=404, detail="nope")

    @app.get("/background")
    async def background(tasks: BackgroundTasks):
        tasks.add_task(lambda: logger.info("in background task"))
        return {"ok": True}

    return app


def client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def records_with(caplog, text: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if text in r.getMessage()]


# ---------------------------------------------------------------------------
# Choosing the id
# ---------------------------------------------------------------------------

async def test_an_id_is_generated_and_returned_when_the_client_sends_none():
    async with client(make_app()) as http:
        response = await http.get("/ping")

    assert HEX32.match(response.headers[HEADER_NAME])
    assert response.json()["request_id"] == response.headers[HEADER_NAME]   # handler saw the same id


async def test_every_request_gets_a_different_id():
    async with client(make_app()) as http:
        ids = {(await http.get("/ping")).headers[HEADER_NAME] for _ in range(5)}

    assert len(ids) == 5


async def test_a_well_formed_client_id_is_kept():
    async with client(make_app()) as http:
        response = await http.get("/ping", headers={HEADER_NAME: "frontend-abc_123.xyz"})

    assert response.headers[HEADER_NAME] == "frontend-abc_123.xyz"


@pytest.mark.parametrize(
    "bad",
    # The last-but-one is raw non-ASCII bytes: httpx will not send a non-ASCII str header.
    ["short", "a" * 65, "has space inside", "semi;colon-id", "ctrl\x0bchar-id", "unicode-é-id".encode(), ""],
)
async def test_a_malformed_client_id_is_replaced(bad):
    async with client(make_app()) as http:
        response = await http.get("/ping", headers={HEADER_NAME: bad})

    assert HEX32.match(response.headers[HEADER_NAME])


async def test_choose_request_id_unit():
    assert rid.choose_request_id("abcdefgh") == "abcdefgh"        # 8 chars is the minimum
    assert rid.choose_request_id("abcdefg") != "abcdefg"          # 7 is too short
    assert rid.choose_request_id(None) != rid.choose_request_id(None)


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

async def test_log_lines_written_during_a_request_carry_its_id(caplog):
    caplog.set_level(logging.INFO)
    async with client(make_app()) as http:
        response = await http.get("/ping")

    (record,) = records_with(caplog, "inside ping")
    assert record.request_id == response.headers[HEADER_NAME]


async def test_logs_outside_a_request_show_a_dash(caplog):
    caplog.set_level(logging.INFO)
    logger.info("outside any request")

    (record,) = records_with(caplog, "outside any request")
    assert record.request_id == "-"


async def test_the_id_is_cleared_after_the_request_finishes():
    async with client(make_app()) as http:
        await http.get("/ping")

    assert rid.get_request_id() == "-"


async def test_concurrent_requests_keep_their_own_ids(caplog):
    caplog.set_level(logging.INFO)
    async with client(make_app()) as http:
        responses = await asyncio.gather(*(http.get(f"/slow/r{i}") for i in range(6)))

    for i, response in enumerate(responses):
        (record,) = records_with(caplog, f"slow finished r{i}")
        assert record.request_id == response.headers[HEADER_NAME] == response.json()["request_id"]


async def test_background_tasks_log_with_the_request_id(caplog):
    caplog.set_level(logging.INFO)
    async with client(make_app()) as http:
        response = await http.get("/background")

    (record,) = records_with(caplog, "in background task")
    assert record.request_id == response.headers[HEADER_NAME]


async def test_the_configured_format_prints_the_id():
    """LOG_FORMAT must reference the attribute the hook provides."""
    formatter = logging.Formatter(rid.LOG_FORMAT)
    token = rid.request_id_var.set("abc12345")
    try:
        # Real logging builds records through the factory, so do the same here.
        record = logging.getLogRecordFactory()("x", logging.INFO, __file__, 1, "hello", (), None)
        line = formatter.format(record)
    finally:
        rid.request_id_var.reset(token)

    assert "| abc12345 | hello" in line


# ---------------------------------------------------------------------------
# Error responses
# ---------------------------------------------------------------------------

async def test_handled_errors_still_carry_the_header():
    async with client(make_app()) as http:
        response = await http.get("/missing")

    assert response.status_code == 404
    assert HEX32.match(response.headers[HEADER_NAME])


async def test_unknown_routes_carry_the_header():
    async with client(make_app()) as http:
        response = await http.get("/no-such-route")

    assert response.status_code == 404
    assert HEX32.match(response.headers[HEADER_NAME])


async def test_an_unhandled_error_returns_500_with_the_id_in_header_body_and_log(caplog):
    caplog.set_level(logging.INFO)
    async with client(make_app()) as http:
        response = await http.get("/boom", headers={HEADER_NAME: "client-sent-id-1"})

    assert response.status_code == 500
    assert response.headers[HEADER_NAME] == "client-sent-id-1"
    assert response.json() == {"detail": "Internal server error", "request_id": "client-sent-id-1"}

    (record,) = records_with(caplog, "Unhandled error")
    assert record.request_id == "client-sent-id-1"          # the traceback is findable by id


# ---------------------------------------------------------------------------
# Wiring in the real app
# ---------------------------------------------------------------------------

async def test_the_real_app_returns_the_header():
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/health")

    assert response.status_code == 200
    assert HEX32.match(response.headers[HEADER_NAME])


async def test_the_real_app_lets_browsers_read_the_header():
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/health", headers={"Origin": "http://localhost:3000"})

    exposed = response.headers.get("access-control-expose-headers", "")
    assert HEADER_NAME.lower() in exposed.lower()

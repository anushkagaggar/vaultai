"""Record and replay LLM replies, so LLM suites can run in CI with no API key and the same score every time.

    live    calls Groq as usual (scores can move between runs: the provider is not perfectly deterministic)
    record  calls Groq and saves each reply in evals/recorded/<suite>.jsonl (a "cassette")
    replay  answers every call from the cassette: no network, no API key, identical score every run
    update  (--record-missing) answers from the cassette where it can and calls Groq only for requests it has
            never seen, then saves exactly the replies this run used. Use it when only PART of a suite's calls
            changed (e.g. a new judge prompt): the unchanged calls keep their old replies, so the comparison is
            fair, and replies nothing asks for any more are dropped.

How it works: app.llm.gateway.use_transport() swaps the HTTP layer under every chat() call, so no
call site changes. A reply is looked up by a hash of the exact request body (model, messages with the
full prompt, temperature, max_tokens, ...). So when a prompt, a model or an input row changes, its key
changes, the lookup misses and the run FAILS with "re-record" instead of quietly scoring old replies.

Cassettes are committed to git. Only synthetic eval inputs belong in them; never record real user data.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import httpx

from app.llm.gateway import use_transport

RECORDED_DIR = Path(__file__).resolve().parent / "recorded"
MODES = ("live", "record", "replay", "update")

# The real network, as a factory so tests can swap it for a MockTransport.
_network_transport = httpx.AsyncHTTPTransport


class ReplayMiss(RuntimeError):
    """Replay found no saved reply for a request. Not an LLMError on purpose: callers that fall back
    on LLM errors must not hide it."""


def request_key(url_path: str, payload: dict) -> str:
    canonical = json.dumps({"path": url_path, "payload": payload}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _slim(body: dict) -> dict:
    """Only what the gateway reads, so cassettes stay small and free of provider ids and timestamps."""
    choices = []
    for choice in body.get("choices") or []:
        message = choice.get("message") or {}
        choices.append({
            "message": {"role": message.get("role", "assistant"), "content": message.get("content")},
            "finish_reason": choice.get("finish_reason"),
        })
    return {"model": body.get("model"), "choices": choices, "usage": body.get("usage") or {}}


class Cassette:
    """Saved replies for one suite, keyed by request_key. One JSON object per line, sorted by key."""

    def __init__(self, path: Path):
        self.path = path
        self.entries: dict[str, dict] = {}
        self.hits = 0
        self.misses: list[dict] = []

    @classmethod
    def load(cls, path: Path) -> "Cassette":
        if not path.exists():
            raise FileNotFoundError(f"no recordings at {path}; run the suite once with --record")
        cassette = cls(path)
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.strip():
                try:
                    entry = json.loads(line)
                    cassette.entries[entry["key"]] = entry
                except (json.JSONDecodeError, KeyError) as exc:
                    raise ValueError(f"{path.name} line {number}: not a recording ({exc})") from None
        return cassette

    def save(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(self.entries[k], ensure_ascii=False, sort_keys=True) for k in sorted(self.entries)]
        self.path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return self.path

    def stats(self) -> dict:
        return {"recordings": len(self.entries), "hits": self.hits, "misses": len(self.misses)}


def _payload(request: httpx.Request) -> dict:
    return json.loads(request.content.decode("utf-8") or "{}")


class RecordTransport(httpx.AsyncBaseTransport):
    """Passes each request to the real API and saves every successful reply."""

    needs_api_key = True

    def __init__(self, cassette: Cassette, inner: Optional[httpx.AsyncBaseTransport] = None,
                 previous: Optional[Cassette] = None):
        self.cassette = cassette
        self.inner = inner                  # tests pass a MockTransport; None = the real network
        self.previous = previous            # update mode: replies to reuse instead of calling the API

    async def _send(self, request: httpx.Request) -> tuple[httpx.Response, bytes]:
        if self.inner is not None:
            response = await self.inner.handle_async_request(request)
            return response, await response.aread()
        # A connection pool per request: the gateway closes its client (and with it this transport)
        # after every call, so nothing long-lived may hang off this object.
        async with _network_transport() as network:
            response = await network.handle_async_request(request)
            return response, await response.aread()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        payload = _payload(request)
        if self.previous is not None:
            key = request_key(request.url.path, payload)
            entry = self.previous.entries.get(key)
            if entry is not None:
                self.cassette.entries[key] = entry
                self.cassette.hits += 1
                return _replayed(entry, request)
        response, body = await self._send(request)
        if 200 <= response.status_code < 300:
            key = request_key(request.url.path, payload)
            entry = {"key": key, "model": payload.get("model"), "request": payload}
            if payload.get("stream"):
                entry["sse"] = body.decode("utf-8")
            else:
                entry["response"] = _slim(json.loads(body))
            self.cassette.entries.setdefault(key, entry)
        # Fresh response: the body is already decoded, so the original encoding headers must not travel with it.
        return httpx.Response(
            response.status_code,
            headers={"content-type": response.headers.get("content-type", "application/json")},
            content=body,
            request=request,
        )

    async def aclose(self) -> None:
        """No-op: called each time the gateway closes its per-call client."""


class ReplayTransport(httpx.AsyncBaseTransport):
    """Answers from the cassette. Never touches the network."""

    needs_api_key = False

    def __init__(self, cassette: Cassette):
        self.cassette = cassette

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        payload = _payload(request)
        key = request_key(request.url.path, payload)
        entry = self.cassette.entries.get(key)
        if entry is None:
            self.cassette.misses.append({"key": key, "model": payload.get("model")})
            raise ReplayMiss(
                f"no recorded reply for this request (key {key[:12]}); the prompt, model or input changed "
                f"since {self.cassette.path.name} was recorded: run the suite with --record"
            )
        self.cassette.hits += 1
        return _replayed(entry, request)


def _replayed(entry: dict, request: httpx.Request) -> httpx.Response:
    if "sse" in entry:
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=entry["sse"].encode("utf-8"), request=request)
    return httpx.Response(200, json=entry["response"], request=request)


@contextmanager
def llm_calls(mode: str, suite: str, directory: Optional[Path] = None) -> Iterator[Optional[Cassette]]:
    """Run the block's LLM calls live, recording, or from recordings. Yields the cassette (None when live).

    In record and update mode the cassette starts empty and is written only if the block finishes, so it
    always holds exactly the replies of one complete run.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if mode == "live":
        yield None
        return
    path = (directory or RECORDED_DIR) / f"{suite}.jsonl"
    if mode in ("record", "update"):
        cassette = Cassette(path)
        previous = Cassette.load(path) if mode == "update" and path.exists() else None
        transport: httpx.AsyncBaseTransport = RecordTransport(cassette, previous=previous)
    else:
        cassette = Cassette.load(path)
        transport = ReplayTransport(cassette)
    with use_transport(transport):
        yield cassette
    if mode in ("record", "update"):
        cassette.save()

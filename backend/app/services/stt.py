"""Speech to text (V6): Groq's hosted Whisper.

The browser records a short clip (MediaRecorder) and POSTs it to /voice/transcribe; this module
sends it on to Groq's /audio/transcriptions endpoint and returns the text. Audio lives only in
memory for the length of the request, it is never written to disk or kept in the database.

Nothing here talks to the database. The route owns authentication, size limits and rate limiting.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

import httpx

from app.llm.gateway import GROQ_BASE_URL, LLMConfigError, _get_api_key
from app.observability.metrics import STT_AUDIO_SECONDS, STT_REQUESTS, STT_SECONDS

logger = logging.getLogger("vaultai.stt")

TRANSCRIBE_URL = f"{GROQ_BASE_URL}/audio/transcriptions"
DEFAULT_STT_MODEL = "whisper-large-v3-turbo"        # override with STT_MODEL

MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_AUDIO_SECONDS = 65          # the browser stops at 60 s; a little slack for encoder padding
TIMEOUT_S = 30.0
LANGUAGES = frozenset({"en", "hi"})                 # the hints the app offers; anything else = auto-detect
NO_SPEECH_THRESHOLD = 0.8       # Whisper invents text ("Thank you.") for silence; its own score tells us

_RETRYABLE_STATUS = {500, 502, 503, 504}

# Whisper continues in the style of a short "prompt". Showing it what an expense sentence looks like makes it
# keep words such as "add" and write amounts as digits ("450", not "four fifty" or "4.50"). Kept well under its limit.
PROMPT_DEFAULT = (
    "Expense log. Spent 450 rupees on groceries yesterday. Add 1200 rupees for electricity bill. "
    "Paid 150 rupees for auto today. Bought medicine for 300 rupees."
)
PROMPT_HINDI = "खर्च जोड़ो। कल किराने पर 450 रुपये खर्च किए। बिजली के बिल के लिए 1200 रुपये जोड़ो। आज ऑटो में 150 रुपये दिए।"

# Language auto-detection is unreliable on short clips with an Indian accent (it has answered "icelandic").
# When it picks anything outside this set the clip is transcribed again with the language forced.
EXPECTED_LANGUAGES = frozenset({"english", "hindi"})
REDETECT_AS = {"urdu": "hi"}            # Hindi speech is sometimes labelled Urdu; every other wrong guess becomes English


class STTError(Exception):
    """Transcription failed. str(exc) is safe to show to the user; `status_code` is the HTTP status to answer with."""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Transcript:
    text: str
    language: Optional[str]         # as Whisper reports it, e.g. "english", "hindi"
    duration: Optional[float]       # seconds of audio


# ---------------------------------------------------------------------------
# File type
# ---------------------------------------------------------------------------

def sniff_audio(content: bytes) -> Optional[tuple[str, str]]:
    """(file extension, MIME type) decided from the first bytes, or None if it is not audio we accept.

    The name and Content-Type the browser sends are never trusted. What MediaRecorder produces:
    WebM (Chrome, Edge), Ogg (Firefox), MP4/M4A (Safari). WAV and MP3 are accepted too.
    """
    head = content[:16]
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm", "audio/webm"
    if head[:4] == b"OggS":
        return "ogg", "audio/ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav", "audio/wav"
    if head[4:8] == b"ftyp":
        return "m4a", "audio/mp4"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3", "audio/mpeg"
    return None


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------

def _no_speech(segments) -> bool:
    if not isinstance(segments, list) or not segments:
        return False
    scores = [s.get("no_speech_prob") for s in segments if isinstance(s, dict)]
    return bool(scores) and all(isinstance(p, (int, float)) and p > NO_SPEECH_THRESHOLD for p in scores)


async def _post(client: httpx.AsyncClient, files: dict, data: dict, headers: dict) -> httpx.Response:
    """One retry for a server error or a dropped connection; a rate limit (429) is not retried."""
    last_error: Optional[Exception] = None
    for attempt in (1, 2):
        try:
            response = await client.post(TRANSCRIBE_URL, headers=headers, files=files, data=data)
        except httpx.TimeoutException as exc:
            raise STTError("Transcription took too long. Please try again.", 504) from exc
        except httpx.HTTPError as exc:
            last_error = exc
            logger.warning("stt connection error (attempt %d): %s", attempt, exc)
            continue
        if response.status_code in _RETRYABLE_STATUS and attempt == 1:
            logger.warning("stt http=%d (attempt 1), retrying", response.status_code)
            continue
        return response
    raise STTError("Could not reach the transcription service. Please try again.") from last_error


async def _request(
    client: Optional[httpx.AsyncClient],
    content: bytes,
    ext: str,
    mime: str,
    language: Optional[str],
    model: str,
    headers: dict,
) -> dict:
    """One call to Whisper. Returns the reply body; raises STTError for every kind of failure."""
    started = time.perf_counter()
    data = {
        "model": model,
        "response_format": "verbose_json",
        "temperature": "0",
        "prompt": PROMPT_HINDI if language == "hi" else PROMPT_DEFAULT,
    }
    if language in LANGUAGES:
        data["language"] = language
    files = {"file": (f"audio.{ext}", content, mime)}

    if client is not None:
        response = await _post(client, files, data, headers)
    else:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as owned:
            response = await _post(owned, files, data, headers)

    elapsed = time.perf_counter() - started
    STT_SECONDS.observe(elapsed)
    logger.info("stt model=%s lang=%s http=%d bytes=%d elapsed=%.2fs", model, language or "auto", response.status_code, len(content), elapsed)

    if response.status_code == 429:
        raise STTError("Voice input is busy right now. Please wait a minute and try again.", 429)
    if response.status_code in (400, 413, 422):
        raise STTError("That recording could not be read. Please try recording again.", 422)
    if response.status_code >= 400:
        raise STTError("The transcription service is unavailable. Please try again or type your message.")

    try:
        body = response.json()
    except ValueError as exc:
        raise STTError("The transcription service sent an unreadable reply. Please try again.") from exc
    if not isinstance(body, dict):
        raise STTError("The transcription service sent an unreadable reply. Please try again.")

    duration = body.get("duration")
    if isinstance(duration, (int, float)):
        STT_AUDIO_SECONDS.inc(duration)             # compare with Groq's audio-seconds-per-hour limit
    return body


async def transcribe(
    content: bytes,
    ext: str,
    mime: str,
    language: Optional[str] = None,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> Transcript:
    """Transcribe one clip. `ext` and `mime` come from sniff_audio. Raises STTError."""
    try:
        api_key = _get_api_key()
    except LLMConfigError as exc:
        logger.error("stt is not configured: %s", exc)
        STT_REQUESTS.labels("failed").inc()
        raise STTError("Voice input is not available right now.") from exc

    model = os.getenv("STT_MODEL") or DEFAULT_STT_MODEL
    headers = {"Authorization": f"Bearer {api_key}"}
    hint = language if language in LANGUAGES else None

    try:
        body = await _request(client, content, ext, mime, hint, model, headers)

        detected = body.get("language")
        detected = detected.lower() if isinstance(detected, str) else None
        if hint is None and detected is not None and detected not in EXPECTED_LANGUAGES:
            forced = REDETECT_AS.get(detected, "en")
            logger.info("stt auto-detect answered %r; transcribing again as %s", detected, forced)
            body = await _request(client, content, ext, mime, forced, model, headers)
            detected = body.get("language")
            detected = detected.lower() if isinstance(detected, str) else None

        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        duration = body.get("duration")
        duration = float(duration) if isinstance(duration, (int, float)) else None

        if duration is not None and duration > MAX_AUDIO_SECONDS:
            raise STTError(f"That recording is too long (limit {MAX_AUDIO_SECONDS - 5} seconds).", 413)
        if not text or _no_speech(body.get("segments")):
            raise STTError("I could not hear any speech. Please try again, closer to the microphone.", 422)

        STT_REQUESTS.labels("ok").inc()
        return Transcript(text=text, language=detected, duration=duration)
    except STTError as exc:
        STT_REQUESTS.labels("failed").inc()
        logger.info("stt failed: %s", exc)
        raise

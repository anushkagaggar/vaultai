"""V6 voice input: file sniffing, the Whisper service (mocked Groq) and the /voice/transcribe API.

No real network: Groq is replaced by httpx.MockTransport, and the API tests replace the service.
"""
from __future__ import annotations

import json

import httpx
import pytest
from prometheus_client import REGISTRY

from app.routes import voice as voice_route
from app.services import stt
from app.services.stt import STTError, Transcript, sniff_audio, transcribe
from test_bills_api import api, new_user                  # tests/ is on sys.path (no __init__.py)

pytestmark = pytest.mark.asyncio

WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64


def sample(name: str, **labels) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("STT_MODEL", raising=False)


def groq_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def ok_reply(text="spent 450 on groceries yesterday", duration=3.2, language="english", segments=None):
    body = {"text": text, "language": language, "duration": duration}
    if segments is not None:
        body["segments"] = segments
    return httpx.Response(200, json=body)


# ---------------------------------------------------------------------------
# File type
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("content, expected", [
    (b"\x1a\x45\xdf\xa3" + b"0" * 20, ("webm", "audio/webm")),
    (b"OggS" + b"0" * 20, ("ogg", "audio/ogg")),
    (b"RIFF\x00\x00\x00\x00WAVEfmt " + b"0" * 8, ("wav", "audio/wav")),
    (b"\x00\x00\x00\x18ftypmp42" + b"0" * 8, ("m4a", "audio/mp4")),
    (b"ID3\x03" + b"0" * 20, ("mp3", "audio/mpeg")),
    (b"\xff\xfb\x90\x00" + b"0" * 20, ("mp3", "audio/mpeg")),
])
def test_audio_is_recognised_by_its_bytes(content, expected):
    assert sniff_audio(content) == expected


@pytest.mark.parametrize("content", [b"", b"MZ\x90\x00" + b"0" * 20, b"%PDF-1.7 hello", b"<html>", b"\xff\xd8\xff\xe0" + b"0" * 20])
def test_other_files_are_not_audio(content):
    assert sniff_audio(content) is None


def test_riff_that_is_not_wave_is_rejected():
    assert sniff_audio(b"RIFF\x00\x00\x00\x00AVI LIST" + b"0" * 8) is None


# ---------------------------------------------------------------------------
# The Whisper service
# ---------------------------------------------------------------------------

async def test_transcribe_sends_the_clip_and_returns_the_text():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read()
        return ok_reply()

    before = sample("vaultai_stt_total", outcome="ok")
    result = await transcribe(WEBM, "webm", "audio/webm", "hi", client=groq_client(handler))

    assert result == Transcript(text="spent 450 on groceries yesterday", language="english", duration=3.2)
    assert seen["url"] == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer test-key"
    body = seen["body"]
    assert b'filename="audio.webm"' in body and b"whisper-large-v3-turbo" in body and b"verbose_json" in body
    assert b'name="language"' in body and b"\r\n\r\nhi\r\n" in body
    assert sample("vaultai_stt_total", outcome="ok") == before + 1


async def test_language_hint_is_only_sent_for_supported_languages():
    bodies = []

    def handler(request):
        bodies.append(request.read())
        return ok_reply()

    client = groq_client(handler)
    await transcribe(WEBM, "webm", "audio/webm", "fr", client=client)
    await transcribe(WEBM, "webm", "audio/webm", None, client=client)

    assert all(b'name="language"' not in b for b in bodies)


async def test_model_can_be_changed_with_an_environment_variable(monkeypatch):
    monkeypatch.setenv("STT_MODEL", "whisper-large-v3")
    seen = []

    def handler(request):
        seen.append(request.read())
        return ok_reply()

    await transcribe(WEBM, "webm", "audio/webm", client=groq_client(handler))

    assert b"whisper-large-v3" in seen[0] and b"turbo" not in seen[0]


async def test_a_server_error_is_retried_once():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="busy") if len(calls) == 1 else ok_reply()

    result = await transcribe(WEBM, "webm", "audio/webm", client=groq_client(handler))

    assert result.text and len(calls) == 2


async def test_a_rate_limit_is_not_retried_and_is_reported_as_busy():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, text="slow down")

    with pytest.raises(STTError) as caught:
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(handler))

    assert caught.value.status_code == 429 and "busy" in str(caught.value) and len(calls) == 1


async def test_the_provider_rejecting_the_clip_gives_a_try_again_message():
    with pytest.raises(STTError) as caught:
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: httpx.Response(400, text="bad audio")))

    assert caught.value.status_code == 422 and "try recording again" in str(caught.value)


async def test_a_timeout_is_a_504_and_never_leaks_details():
    def handler(request):
        raise httpx.ReadTimeout("secret internal detail")

    with pytest.raises(STTError) as caught:
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(handler))

    assert caught.value.status_code == 504 and "secret" not in str(caught.value)


async def test_silence_is_reported_instead_of_a_made_up_sentence():
    segments = [{"no_speech_prob": 0.95}, {"no_speech_prob": 0.9}]

    with pytest.raises(STTError) as caught:
        await transcribe(WEBM, "webm", "audio/webm",
                         client=groq_client(lambda r: ok_reply("Thank you.", segments=segments)))

    assert caught.value.status_code == 422 and "could not hear" in str(caught.value)


async def test_speech_with_one_quiet_segment_is_kept():
    segments = [{"no_speech_prob": 0.95}, {"no_speech_prob": 0.02}]

    result = await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: ok_reply(segments=segments)))

    assert result.text.startswith("spent 450")


async def test_an_empty_transcript_is_an_error():
    with pytest.raises(STTError):
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: ok_reply("   ")))


async def test_a_clip_longer_than_the_limit_is_refused():
    with pytest.raises(STTError) as caught:
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: ok_reply(duration=300.0)))

    assert caught.value.status_code == 413


async def test_audio_seconds_are_counted_for_the_quota_dashboard():
    before = sample("vaultai_stt_audio_seconds_total")

    await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: ok_reply(duration=4.5)))

    assert sample("vaultai_stt_audio_seconds_total") == pytest.approx(before + 4.5)


async def test_a_missing_api_key_is_a_friendly_error(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    with pytest.raises(STTError) as caught:
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: ok_reply()))

    assert "not available" in str(caught.value) and "GROQ" not in str(caught.value)


async def test_an_unreadable_reply_is_an_error():
    with pytest.raises(STTError):
        await transcribe(WEBM, "webm", "audio/webm", client=groq_client(lambda r: httpx.Response(200, text="<html>")))


# ---------------------------------------------------------------------------
# The /voice/transcribe API
# ---------------------------------------------------------------------------

async def post_audio(client, headers, content=WEBM, name="clip.webm", ctype="audio/webm", **form):
    return await client.post("/voice/transcribe", files={"file": (name, content, ctype)}, data=form, headers=headers)


async def test_transcribe_requires_login():
    async with api() as client:
        response = await client.post("/voice/transcribe", files={"file": ("c.webm", WEBM, "audio/webm")})

    assert response.status_code in (401, 403)


async def test_transcribe_returns_the_text(monkeypatch):
    calls = []

    async def fake(content, ext, mime, language=None, **kwargs):
        calls.append((len(content), ext, mime, language))
        return Transcript(text="add 1200 rupees for electricity bill", language="english", duration=2.0)

    monkeypatch.setattr(voice_route, "transcribe", fake)
    async with api() as client:
        headers = await new_user(client)
        response = await post_audio(client, headers, language="HI ")

    assert response.status_code == 200, response.text
    assert response.json() == {"text": "add 1200 rupees for electricity bill", "language": "english", "duration": 2.0}
    assert calls == [(len(WEBM), "webm", "audio/webm", "hi")]


async def test_the_client_supplied_name_and_type_are_ignored(monkeypatch):
    seen = []

    async def fake(content, ext, mime, language=None, **kwargs):
        seen.append((ext, mime))
        return Transcript("ok", None, None)

    monkeypatch.setattr(voice_route, "transcribe", fake)
    async with api() as client:
        headers = await new_user(client)
        response = await post_audio(client, headers, name="../../etc/passwd.exe", ctype="application/x-msdownload")

    assert response.status_code == 200 and seen == [("webm", "audio/webm")]


async def test_empty_wrong_type_and_oversized_files_are_refused(monkeypatch):
    async def never(*args, **kwargs):
        raise AssertionError("the service must not be called for a rejected file")

    monkeypatch.setattr(voice_route, "transcribe", never)
    monkeypatch.setattr(voice_route, "MAX_AUDIO_BYTES", 100)
    async with api() as client:
        headers = await new_user(client)
        empty = await post_audio(client, headers, content=b"")
        wrong = await post_audio(client, headers, content=b"%PDF-1.7 not audio at all", name="x.webm")
        big = await post_audio(client, headers, content=WEBM + b"\x00" * 200)

    assert (empty.status_code, wrong.status_code, big.status_code) == (400, 415, 413)


async def test_service_errors_keep_their_status_and_message(monkeypatch):
    async def busy(*args, **kwargs):
        raise STTError("Voice input is busy right now. Please wait a minute and try again.", 429)

    monkeypatch.setattr(voice_route, "transcribe", busy)
    async with api() as client:
        headers = await new_user(client)
        response = await post_audio(client, headers)

    assert response.status_code == 429 and "busy" in response.json()["detail"]


async def test_transcribe_is_rate_limited_per_ip(monkeypatch):
    async def fake(*args, **kwargs):
        return Transcript("ok", None, None)

    monkeypatch.setattr(voice_route, "transcribe", fake)
    async with api() as client:
        headers = await new_user(client)
        codes = [(await post_audio(client, headers)).status_code for _ in range(21)]

    assert codes[:20] == [200] * 20 and codes[20] == 429


async def test_the_whole_path_works_against_a_mocked_groq(monkeypatch):
    """Route + service together, only Groq's HTTP endpoint replaced."""
    real_client = httpx.AsyncClient

    def handler(request):
        return ok_reply("spent 450 on groceries yesterday")

    class Patched(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    async with api() as client:                      # build the test client first: the patch below affects every httpx client
        headers = await new_user(client)
        monkeypatch.setattr(stt.httpx, "AsyncClient", Patched)
        response = await post_audio(client, headers)

    assert response.status_code == 200, response.text
    assert json.loads(response.text)["text"] == "spent 450 on groceries yesterday"


# ---------------------------------------------------------------------------
# Language handling (auto-detect once answered "icelandic" for an English sentence)
# ---------------------------------------------------------------------------

def form_fields(body: bytes) -> dict[str, str]:
    """name -> value for the simple text fields of a multipart body (the file part is skipped)."""
    fields = {}
    for part in body.split(b"\r\n--")[0:]:
        if b'name="' in part and b"filename=" not in part:
            name = part.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
            fields[name] = part.split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0].decode("utf-8")
    return fields


async def test_every_request_carries_the_expense_vocabulary_prompt():
    seen = []

    def handler(request):
        seen.append(form_fields(request.read()))
        return ok_reply()

    client = groq_client(handler)
    await transcribe(WEBM, "webm", "audio/webm", "en", client=client)
    await transcribe(WEBM, "webm", "audio/webm", "hi", client=client)

    assert "Add 1200 rupees" in seen[0]["prompt"]
    assert "रुपये" in seen[1]["prompt"] and seen[1]["language"] == "hi"


async def test_a_wrong_auto_detected_language_is_redone_as_english():
    seen = []

    def handler(request):
        fields = form_fields(request.read())
        seen.append(fields.get("language"))
        if "language" not in fields:
            return ok_reply("Sem fór þess spyr og gíl", language="icelandic")
        return ok_reply("spent 450 on groceries yesterday", language="english")

    result = await transcribe(WEBM, "webm", "audio/webm", None, client=groq_client(handler))

    assert seen == [None, "en"]
    assert result.text == "spent 450 on groceries yesterday" and result.language == "english"


async def test_hindi_labelled_as_urdu_is_redone_as_hindi():
    seen = []

    def handler(request):
        fields = form_fields(request.read())
        seen.append(fields.get("language"))
        return ok_reply("x", language="urdu") if "language" not in fields else ok_reply("150 रुपये", language="hindi")

    result = await transcribe(WEBM, "webm", "audio/webm", None, client=groq_client(handler))

    assert seen == [None, "hi"] and result.language == "hindi"


@pytest.mark.parametrize("detected", ["english", "hindi"])
async def test_a_good_auto_detection_is_not_repeated(detected):
    calls = []

    def handler(request):
        calls.append(1)
        return ok_reply(language=detected)

    await transcribe(WEBM, "webm", "audio/webm", None, client=groq_client(handler))

    assert len(calls) == 1


async def test_a_chosen_language_is_never_second_guessed():
    calls = []

    def handler(request):
        calls.append(1)
        return ok_reply(language="icelandic")

    await transcribe(WEBM, "webm", "audio/webm", "en", client=groq_client(handler))

    assert len(calls) == 1


async def test_the_audio_of_both_attempts_counts_toward_the_quota():
    before = sample("vaultai_stt_audio_seconds_total")

    def handler(request):
        return ok_reply(duration=2.0, language="icelandic") if "language" not in form_fields(request.read()) else ok_reply(duration=2.0)

    await transcribe(WEBM, "webm", "audio/webm", None, client=groq_client(handler))

    assert sample("vaultai_stt_audio_seconds_total") == pytest.approx(before + 4.0)

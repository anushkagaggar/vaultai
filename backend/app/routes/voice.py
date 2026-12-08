"""Voice input API (V6).

    POST /voice/transcribe   a short recording -> {text, language, duration}

The browser records with MediaRecorder; the transcript goes into the chat box for the user to
read and edit before sending, it is never acted on automatically. The recording is processed in
memory and never stored.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.middleware.auth import get_current_user
from app.middleware.ratelimit import rate_limited
from app.models.user import User
from app.services.stt import MAX_AUDIO_BYTES, STTError, sniff_audio, transcribe

logger = logging.getLogger("vaultai.voice")

router = APIRouter(prefix="/voice", tags=["voice"])


class TranscriptOut(BaseModel):
    text: str
    language: Optional[str] = None
    duration: Optional[float] = None


@router.post("/transcribe", response_model=TranscriptOut)
async def transcribe_audio(
    file: UploadFile = File(...),
    language: Optional[str] = Form(None),           # "en" or "hi"; anything else means auto-detect
    current_user: User = Depends(get_current_user),
    _: None = Depends(rate_limited(20)),
):
    content = await file.read(MAX_AUDIO_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="The recording is empty")
    if len(content) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail=f"The recording is too large (limit {MAX_AUDIO_BYTES // 1024 // 1024} MB)")

    kind = sniff_audio(content)
    if kind is None:
        raise HTTPException(status_code=415, detail="Unsupported recording. Please try again.")
    ext, mime = kind

    try:
        transcript = await transcribe(content, ext, mime, (language or "").strip().lower() or None)
    except STTError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    return TranscriptOut(text=transcript.text, language=transcript.language, duration=transcript.duration)

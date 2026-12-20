"""Voice: speech-to-text (/api/v1/stt) and text-to-speech (/api/v1/tts) settings and synthesis.

POST /api/v1/stt/transcribe takes the raw bytes of a 16 kHz mono 16-bit WAV and returns the text. The desktop app records
the microphone itself, so no browser microphone permission is involved."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.providers import config_service
from app.infrastructure.db import get_db
from app.infrastructure.models import LLMConfig
from app.permissions.service import record_audit
from app.voice import stt, tts

router = APIRouter(prefix="/api/v1/stt", tags=["voice"])


class STTConfigIn(BaseModel):
    engine: str | None = Field(default=None, description="local | openai | gemini")
    model: str | None = Field(default=None, description="Model for the selected engine")
    language: str | None = Field(default=None, description="Language code such as 'en' or 'ur'; '' = detect")
    silence_ms: int | None = Field(default=None, description="Stop listening after this much silence")
    max_seconds: int | None = None
    keep_loaded_s: int | None = Field(default=None, description="Keep the local model in RAM this long after use (0 = unload at once)")


def _fail(exc: stt.STTError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.get("/config")
def get_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return stt.public_view(config_service.load_stored(db))


@router.put("/config")
def put_config(body: STTConfigIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    stored = config_service.load_stored(db)
    try:
        new = stt.merge_update(stored, body.model_dump(exclude_none=True))
    except stt.STTError as exc:
        raise _fail(exc) from None
    stored["stt"] = new
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()
    record_audit(db, "stt.config_updated", actor="user", target="llm_config", allowed=True, details={
        "engine": new["engine"], "model": new["models"][new["engine"]], "language": new["language"] or "auto",
    })
    db.commit()
    return stt.public_view(stored)


@router.get("/status")
def get_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    cfg = stt.settings_from(config_service.load_stored(db))
    return stt.LOCAL.status(cfg["models"]["local"])


@router.post("/prepare")
def prepare(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Download (first time) and load the local model in the background."""
    cfg = stt.settings_from(config_service.load_stored(db))
    try:
        return stt.LOCAL.prepare(cfg["models"]["local"])
    except stt.STTError as exc:
        raise _fail(exc) from None


@router.post("/unload")
def unload() -> dict[str, Any]:
    stt.LOCAL.unload()
    return {"ok": True}


@router.post("/transcribe")
async def transcribe(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > stt.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="That recording is too large.")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="No audio received.")
    stored = config_service.load_stored(db)
    db.close()  # do not hold a pooled connection while a model is thinking
    try:
        return await run_in_threadpool(stt.transcribe, data, stored)
    except stt.STTError as exc:
        raise _fail(exc) from None


# ----------------------------------------------------------------------------------------------- text-to-speech
tts_router = APIRouter(prefix="/api/v1/tts", tags=["voice"])


class TTSConfigIn(BaseModel):
    mode: str | None = Field(default=None, description="off | voice | always")
    engine: str | None = Field(default=None, description="local | openai | gemini")
    model: str | None = Field(default=None, description="Piper voice (local) or model name for the selected engine")
    voice: str | None = Field(default=None, description="Cloud voice name (OpenAI / Gemini)")
    speed: float | None = None
    max_chars: int | None = Field(default=None, description="Speak at most this many characters of a reply")
    keep_loaded_s: int | None = Field(default=None, description="Keep the local voice in RAM this long after use (0 = unload at once)")


class TTSSpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


def _tts_fail(exc: stt.STTError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@tts_router.get("/config")
def get_tts_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return tts.public_view(config_service.load_stored(db))


@tts_router.put("/config")
def put_tts_config(body: TTSConfigIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    stored = config_service.load_stored(db)
    try:
        new = tts.merge_update(stored, body.model_dump(exclude_none=True))
    except stt.STTError as exc:
        raise _tts_fail(exc) from None
    stored["tts"] = new
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()
    record_audit(db, "tts.config_updated", actor="user", target="llm_config", allowed=True, details={
        "mode": new["mode"], "engine": new["engine"], "model": new["models"][new["engine"]],
    })
    db.commit()
    return tts.public_view(stored)


@tts_router.get("/status")
def get_tts_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    cfg = tts.settings_from(config_service.load_stored(db))
    return tts.LOCAL.status(cfg["models"]["local"])


@tts_router.post("/prepare")
def prepare_tts(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Download the selected local voice in the background."""
    cfg = tts.settings_from(config_service.load_stored(db))
    try:
        return tts.LOCAL.prepare(cfg["models"]["local"])
    except stt.STTError as exc:
        raise _tts_fail(exc) from None


@tts_router.post("/unload")
def unload_tts() -> dict[str, Any]:
    tts.LOCAL.unload()
    return {"ok": True}


@tts_router.post("/speak")
async def speak(body: TTSSpeakIn, db: Session = Depends(get_db)) -> Response:
    """Synthesize `text` (cleaned of markdown and capped) and return it as a PCM16 WAV."""
    stored = config_service.load_stored(db)
    db.close()  # do not hold a pooled connection while a voice model is working
    try:
        out = await run_in_threadpool(tts.speak, body.text, stored)
    except stt.STTError as exc:
        raise _tts_fail(exc) from None
    if out["wav"] is None:
        return Response(status_code=204)
    return Response(
        content=out["wav"],
        media_type="audio/wav",
        headers={"X-TTS-Engine": str(out["engine"]), "X-TTS-Elapsed-Ms": str(out["elapsed_ms"])},
    )

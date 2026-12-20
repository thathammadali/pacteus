"""Text-to-speech: local Piper, or a cloud vendor (OpenAI, Gemini). Every engine returns a PCM16 WAV.

Efficiency rules (same as speech-to-text):
- Nothing heavy is imported or loaded until the first reply is spoken. The local voice is unloaded again after
  `keep_loaded_s` seconds, so an idle server holds no voice model in RAM.
- Text is cleaned and capped before synthesis, so a long reply costs one short clip, not minutes of audio.
- Cloud engines reuse the vendor key and endpoint saved on the AI model tab; keys are never returned or logged."""
from __future__ import annotations

import base64
import gc
import importlib
import importlib.util
import io
import os
import re
import struct
import threading
import time
import wave
from copy import deepcopy
from pathlib import Path
from typing import Any

from app.agent.providers import registry, transport
from app.voice.stt import STTError as TTSError  # same user-facing error type and HTTP status handling

MAX_INPUT_CHARS = 4000

DEFAULTS: dict[str, Any] = {
    "mode": "voice",  # off | voice (replies to things you said by voice) | always (every reply you get in the app)
    "engine": "local",
    "models": {"local": "en_US-lessac-medium", "openai": "gpt-4o-mini-tts", "gemini": "gemini-2.5-flash-preview-tts"},
    "voices": {"openai": "alloy", "gemini": "Kore"},
    "speed": 1.0,
    "max_chars": 600,
    "keep_loaded_s": 60,
}

MODES = ["off", "voice", "always"]
LOCAL_VOICES = [
    "en_US-lessac-medium",
    "en_US-amy-medium",
    "en_US-ryan-medium",
    "en_GB-alba-medium",
    "en_GB-northern_english_male-medium",
    "ar_JO-kareem-medium",
    "hi_IN-pratham-medium",
]
ENGINES: dict[str, dict[str, Any]] = {
    "local": {
        "label": "Local (Piper)",
        "kind": "local",
        "needs_key": False,
        "models": LOCAL_VOICES,
        "voices": [],
        "note": "Runs on the server's CPU; text never leaves it. The voice is loaded only while speaking.",
    },
    "openai": {
        "label": "OpenAI",
        "kind": "cloud",
        "needs_key": True,
        "models": ["gpt-4o-mini-tts", "tts-1", "tts-1-hd"],
        "voices": ["alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer"],
        "note": "The reply text is sent to OpenAI. Uses the key from the AI model tab.",
    },
    "gemini": {
        "label": "Google Gemini",
        "kind": "cloud",
        "needs_key": True,
        "models": ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"],
        "voices": ["Kore", "Puck", "Charon", "Aoede", "Fenrir", "Leda", "Zephyr", "Orus"],
        "note": "The reply text is sent to Google. Uses the key from the AI model tab.",
    },
}

_VOICE_NAME = re.compile(r"^[A-Za-z0-9_]+-[A-Za-z0-9_]+-[A-Za-z0-9_]+$")


def voice_dir() -> Path:
    base = os.environ.get("PACTEUS_VOICE_DIR")
    return Path(base) if base else Path.home() / ".local" / "share" / "pacteus" / "voices"


# --------------------------------------------------------------------------------------------- stored config
def settings_from(stored: dict[str, Any]) -> dict[str, Any]:
    cfg = deepcopy(DEFAULTS)
    raw = (stored or {}).get("tts") or {}
    if raw.get("mode") in MODES:
        cfg["mode"] = raw["mode"]
    if raw.get("engine") in ENGINES:
        cfg["engine"] = raw["engine"]
    for eng, m in (raw.get("models") or {}).items():
        if eng in ENGINES and isinstance(m, str) and m.strip():
            cfg["models"][eng] = m.strip()
    for eng, v in (raw.get("voices") or {}).items():
        if eng in cfg["voices"] and isinstance(v, str) and v.strip():
            cfg["voices"][eng] = v.strip()
    for key, lo, hi, cast in (("speed", 0.5, 2.0, float), ("max_chars", 80, MAX_INPUT_CHARS, int), ("keep_loaded_s", 0, 3600, int)):
        try:
            if key in raw:
                cfg[key] = max(lo, min(hi, cast(raw[key])))
        except (TypeError, ValueError):
            pass
    return cfg


def merge_update(stored: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    cur = settings_from(stored)
    if changes.get("mode") is not None:
        if changes["mode"] not in MODES:
            raise TTSError(f"Mode must be one of: {', '.join(MODES)}")
        cur["mode"] = changes["mode"]
    if changes.get("engine") is not None:
        if changes["engine"] not in ENGINES:
            raise TTSError(f"Unknown engine '{changes['engine']}'. Choose one of: {', '.join(ENGINES)}")
        cur["engine"] = changes["engine"]
    if changes.get("model") is not None:
        model = str(changes["model"]).strip() or DEFAULTS["models"][cur["engine"]]
        if cur["engine"] == "local" and not _VOICE_NAME.match(model):
            raise TTSError("A Piper voice looks like en_US-lessac-medium (language_REGION-name-quality).")
        cur["models"][cur["engine"]] = model
    if changes.get("voice") is not None:
        if cur["engine"] == "local":
            raise TTSError("The local engine picks the voice through the model name.")
        cur["voices"][cur["engine"]] = str(changes["voice"]).strip() or DEFAULTS["voices"][cur["engine"]]
    for key, lo, hi, cast in (("speed", 0.5, 2.0, float), ("max_chars", 80, MAX_INPUT_CHARS, int), ("keep_loaded_s", 0, 3600, int)):
        if changes.get(key) is not None:
            try:
                cur[key] = max(lo, min(hi, cast(changes[key])))
            except (TypeError, ValueError):
                raise TTSError(f"{key} must be a number") from None
    return cur


# --------------------------------------------------------------------------------------------- text cleaning
_CODE_BLOCK = re.compile(r"```.*?```", re.S)
_TAG = re.compile(r"`?\[\s*(?:Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*:\s*([^\]\n]+?)\s*\]`?", re.I)
_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_URL = re.compile(r"https?://\S+")
_SENTENCE_END = re.compile(r"[.!?…。؟](?:[\"')\]]*)\s")


def clean_for_speech(text: str, max_chars: int) -> str:
    """Strip markdown, code and tags, then cut at a sentence boundary near max_chars."""
    t = _CODE_BLOCK.sub(" ", text or "")
    t = _TAG.sub(r"\1", t)
    t = _LINK.sub(r"\1", t)
    t = _URL.sub(" link ", t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)  # headings
    t = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", t, flags=re.M)  # bullets / numbering
    t = re.sub(r"(\*\*|__|\*|_|`|~~)", "", t)
    t = re.sub(r"[|]+", " ", t)
    t = re.sub(r"\s*\n+\s*", ". ", t)  # paragraph breaks become a pause
    t = re.sub(r"\.\s*\.", ".", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) <= max_chars:
        return t
    cut = t[:max_chars]
    ends = [m.end() for m in _SENTENCE_END.finditer(cut + " ")]
    if ends and ends[-1] >= max_chars * 0.5:
        return cut[: ends[-1]].strip()
    return cut.rsplit(" ", 1)[0].strip() + "…"


# --------------------------------------------------------------------------------------------- wav helpers
def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def check_wav(data: bytes) -> None:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getnframes() == 0:
                raise TTSError("The speech engine returned audio in an unexpected format.", 502)
    except (wave.Error, EOFError):
        raise TTSError("The speech engine returned audio in an unexpected format.", 502) from None


# --------------------------------------------------------------------------------------------- local engine (Piper)
class LocalPiper:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._voice: Any = None
        self._voice_name = ""
        self._timer: threading.Timer | None = None
        self.state = "idle"  # idle | downloading | ready | error
        self.message = ""
        self._worker: threading.Thread | None = None

    @staticmethod
    def _pkg() -> str:
        # The library was renamed from `piper` to `piper_tts`; accept either.
        return "piper_tts" if importlib.util.find_spec("piper_tts") else "piper"

    @classmethod
    def installed(cls) -> bool:
        return importlib.util.find_spec("piper_tts") is not None or importlib.util.find_spec("piper") is not None

    @staticmethod
    def _paths(name: str) -> tuple[Path, Path]:
        d = voice_dir()
        return d / f"{name}.onnx", d / f"{name}.onnx.json"

    def downloaded(self, name: str) -> bool:
        onnx, cfg = self._paths(name)
        return onnx.is_file() and cfg.is_file()

    def status(self, name: str) -> dict[str, Any]:
        return {
            "installed": self.installed(),
            "downloaded": self.downloaded(name),
            "loaded": self._voice is not None,
            "loaded_voice": self._voice_name or None,
            "state": self.state,
            "message": self.message,
        }

    def unload(self) -> None:
        with self._lock:
            self._voice, self._voice_name = None, ""
            if self._timer:
                self._timer.cancel()
                self._timer = None
        gc.collect()

    def _arm_unload(self, keep_s: int) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if keep_s <= 0:
            self.unload()
            return
        t = threading.Timer(keep_s, self.unload)
        t.daemon = True
        t.start()
        self._timer = t

    def prepare(self, name: str) -> dict[str, Any]:
        if not self.installed():
            raise TTSError("Local speech is not installed on the server. Run: backend/.venv/bin/pip install piper-tts", 501)
        if not _VOICE_NAME.match(name):
            raise TTSError("That is not a valid Piper voice name.")
        with self._lock:
            if self._worker and self._worker.is_alive():
                return self.status(name)
            self.state, self.message = "downloading", f"Downloading voice '{name}' (first time only)…"

            def work() -> None:
                try:
                    download_voice = importlib.import_module(self._pkg() + ".download_voices").download_voice

                    d = voice_dir()
                    d.mkdir(parents=True, exist_ok=True)
                    download_voice(name, d)
                    with self._lock:
                        self.state, self.message = "ready", "Ready."
                except Exception as exc:
                    with self._lock:
                        self.state, self.message = "error", f"{type(exc).__name__}: {str(exc)[:300]}"

            self._worker = threading.Thread(target=work, name="tts-prepare", daemon=True)
            self._worker.start()
        return self.status(name)

    def _load(self, name: str):
        PiperVoice = importlib.import_module(self._pkg()).PiperVoice

        onnx, cfg = self._paths(name)
        return PiperVoice.load(str(onnx), config_path=str(cfg))

    def synthesize(self, text: str, name: str, speed: float, keep_s: int) -> bytes:
        if not self.installed():
            raise TTSError("Local speech is not installed on the server. Run: backend/.venv/bin/pip install piper-tts", 501)
        with self._lock:
            if self._worker and self._worker.is_alive():
                raise TTSError(f"The voice '{name}' is still downloading. Try again in a moment.", 409)
            if not self.downloaded(name):
                raise TTSError(f"The voice '{name}' is not downloaded yet. Open Settings → Voice and press “Download voice”.", 412)
            if self._voice is None or self._voice_name != name:
                try:
                    self._voice, self._voice_name = self._load(name), name
                except Exception:
                    raise TTSError("The voice could not be loaded. See Settings → Voice.", 500) from None
            buf = io.BytesIO()
            try:
                SynthesisConfig = importlib.import_module(self._pkg()).SynthesisConfig

                syn = SynthesisConfig(length_scale=1.0 / max(0.5, min(2.0, speed)))
                with wave.open(buf, "wb") as w:
                    self._voice.synthesize_wav(text, w, syn_config=syn)
            except TTSError:
                raise
            except Exception:
                raise TTSError("The voice could not speak that text.", 500) from None
            self._arm_unload(keep_s)
        return buf.getvalue()


LOCAL = LocalPiper()


# --------------------------------------------------------------------------------------------- cloud engines
def _http_error(vendor: str, exc: Exception) -> TTSError:
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    if code in (401, 403):
        return TTSError(f"{vendor} rejected the API key.", 502)
    if code == 429:
        return TTSError(f"{vendor} is rate-limiting requests. Try again shortly.", 502)
    if code:
        return TTSError(f"{vendor} returned an error ({code}).", 502)
    return TTSError(f"Could not reach {vendor}.", 502)


def _require_key(provider: str, stored: dict[str, Any]) -> str:
    key, _src = registry.resolve_key(provider, stored)
    if not key or key == registry.LOCAL_PLACEHOLDER_KEY:
        raise TTSError(f"Add your {registry.SPECS[provider].label} API key on the AI model tab first.", 412)
    return key


def _openai(text: str, cfg: dict[str, Any], stored: dict[str, Any]) -> bytes:
    key = _require_key("openai", stored)
    base = registry.resolved_base_url("openai", stored).rstrip("/")
    body = {
        "model": cfg["models"]["openai"],
        "voice": cfg["voices"]["openai"],
        "input": text,
        "response_format": "wav",
        "speed": cfg["speed"],
    }
    try:
        r = transport.sync_client().post(
            f"{base}/audio/speech", headers={"Authorization": f"Bearer {key}"}, json=body, timeout=60.0
        )
        r.raise_for_status()
        return r.content
    except Exception as exc:
        raise _http_error("OpenAI", exc) from None


def _gemini(text: str, cfg: dict[str, Any], stored: dict[str, Any]) -> bytes:
    key = _require_key("gemini", stored)
    base = registry.resolved_base_url("gemini", stored).rstrip("/")
    if base.endswith("/openai"):
        base = base[: -len("/openai")]
    body = {
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": cfg["voices"]["gemini"]}}},
        },
    }
    try:
        r = transport.sync_client().post(
            f"{base}/models/{cfg['models']['gemini']}:generateContent",
            headers={"x-goog-api-key": key},
            json=body,
            timeout=60.0,
        )
        r.raise_for_status()
        parts = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    except Exception as exc:
        raise _http_error("Google Gemini", exc) from None
    for p in parts:
        inline = p.get("inlineData") or p.get("inline_data")
        if inline and inline.get("data"):
            mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
            m = re.search(r"rate=(\d+)", mime)
            rate = int(m.group(1)) if m else 24000
            raw = base64.b64decode(inline["data"])
            return raw if raw[:4] == b"RIFF" else pcm_to_wav(raw, rate)  # Gemini returns raw 16-bit PCM
    raise TTSError("Google Gemini returned no audio.", 502)


# --------------------------------------------------------------------------------------------- entry point
def speak(text: str, stored: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Blocking; call from a worker thread. Returns {wav, engine, model, chars, elapsed_ms} (wav is None for empty text)."""
    cfg = settings_from(stored)
    spoken = clean_for_speech(text[:MAX_INPUT_CHARS * 4], cfg["max_chars"])
    if not spoken:
        return {"wav": None, "engine": None, "model": None, "chars": 0, "elapsed_ms": 0}
    engine = cfg["engine"]
    t0 = time.perf_counter()
    if engine == "local":
        wav = LOCAL.synthesize(spoken, cfg["models"]["local"], cfg["speed"], cfg["keep_loaded_s"])
    elif engine == "openai":
        wav = _openai(spoken, cfg, stored)
    else:
        wav = _gemini(spoken, cfg, stored)
    check_wav(wav)
    return {
        "wav": wav,
        "engine": engine,
        "model": cfg["models"][engine],
        "chars": len(spoken),
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
    }


def public_view(stored: dict[str, Any]) -> dict[str, Any]:
    cfg = settings_from(stored)
    engines = []
    for eid, meta in ENGINES.items():
        item = {"id": eid, **meta}
        if eid in ("openai", "gemini"):
            key, src = registry.resolve_key(eid, stored)
            item["has_key"] = bool(key)
            item["key_source"] = src
        engines.append(item)
    eng = cfg["engine"]
    return {
        "mode": cfg["mode"],
        "engine": eng,
        "model": cfg["models"][eng],
        "voice": cfg["voices"].get(eng),
        "models": cfg["models"],
        "voices": cfg["voices"],
        "speed": cfg["speed"],
        "max_chars": cfg["max_chars"],
        "keep_loaded_s": cfg["keep_loaded_s"],
        "engines": engines,
        "local": LOCAL.status(cfg["models"]["local"]),
    }

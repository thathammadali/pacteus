"""Speech-to-text: local Whisper (faster-whisper) or a cloud vendor (OpenAI, Gemini).

Efficiency rules:
- Nothing heavy is imported until the first transcription. The local model is loaded on demand and unloaded again after
  `keep_loaded_s` seconds of silence (0 = right after each use), so an idle server holds no model in RAM.
- Audio arrives as 16 kHz mono 16-bit WAV (a few hundred KB), is validated with the stdlib and decoded without ffmpeg.
- Cloud engines reuse the vendor key and endpoint saved on the AI model tab; keys are never returned or logged."""
from __future__ import annotations

import base64
import gc
import importlib.util
import io
import os
import threading
import time
import wave
from copy import deepcopy
from typing import Any

from app.agent.providers import registry, transport

MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_SECONDS = 120
MIN_AUDIO_SECONDS = 0.3

DEFAULTS: dict[str, Any] = {
    "engine": "local",
    "models": {"local": "base", "openai": "gpt-4o-mini-transcribe", "gemini": "gemini-2.5-flash"},
    "language": "",  # "" = detect automatically
    "silence_ms": 1800,  # the desktop app stops listening after this much silence once you have spoken
    "max_seconds": 60,
    "keep_loaded_s": 60,
}

LOCAL_MODELS = ["tiny", "base", "small", "medium", "distil-large-v3", "large-v3-turbo"]
ENGINES: dict[str, dict[str, Any]] = {
    "local": {
        "label": "Local Whisper",
        "kind": "local",
        "needs_key": False,
        "models": LOCAL_MODELS,
        "note": "Runs on the server's CPU; audio never leaves it. The model is loaded only while you talk.",
    },
    "openai": {
        "label": "OpenAI",
        "kind": "cloud",
        "needs_key": True,
        "models": ["gpt-4o-mini-transcribe", "gpt-4o-transcribe", "whisper-1"],
        "note": "Your recording is sent to OpenAI. Uses the key from the AI model tab.",
    },
    "gemini": {
        "label": "Google Gemini",
        "kind": "cloud",
        "needs_key": True,
        "models": ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro"],
        "note": "Your recording is sent to Google. Uses the key from the AI model tab.",
    },
}


_MODEL_REPOS = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


class STTError(Exception):
    """A problem the user can act on. `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------------------------- stored config
def settings_from(stored: dict[str, Any]) -> dict[str, Any]:
    cfg = deepcopy(DEFAULTS)
    raw = (stored or {}).get("stt") or {}
    if raw.get("engine") in ENGINES:
        cfg["engine"] = raw["engine"]
    for eng, m in (raw.get("models") or {}).items():
        if eng in ENGINES and isinstance(m, str) and m.strip():
            cfg["models"][eng] = m.strip()
    if isinstance(raw.get("language"), str):
        cfg["language"] = raw["language"].strip()
    for key, lo, hi in (("silence_ms", 600, 10000), ("max_seconds", 5, MAX_AUDIO_SECONDS), ("keep_loaded_s", 0, 3600)):
        try:
            if key in raw:
                cfg[key] = max(lo, min(hi, int(raw[key])))
        except (TypeError, ValueError):
            pass
    return cfg


def merge_update(stored: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Return the new `stt` block for `stored` after applying `changes` (validated)."""
    cur = settings_from(stored)
    if changes.get("engine") is not None:
        if changes["engine"] not in ENGINES:
            raise STTError(f"Unknown engine '{changes['engine']}'. Choose one of: {', '.join(ENGINES)}")
        cur["engine"] = changes["engine"]
    if changes.get("model") is not None:
        cur["models"][cur["engine"]] = str(changes["model"]).strip() or DEFAULTS["models"][cur["engine"]]
    if changes.get("language") is not None:
        lang = str(changes["language"]).strip().lower()
        if lang and (len(lang) > 8 or not lang.replace("-", "").isalpha()):
            raise STTError("Language must be a code such as 'en' or 'ur', or empty to detect it.")
        cur["language"] = lang
    for key, lo, hi in (("silence_ms", 600, 10000), ("max_seconds", 5, MAX_AUDIO_SECONDS), ("keep_loaded_s", 0, 3600)):
        if changes.get(key) is not None:
            try:
                cur[key] = max(lo, min(hi, int(changes[key])))
            except (TypeError, ValueError):
                raise STTError(f"{key} must be a number") from None
    return cur


# --------------------------------------------------------------------------------------------- audio helpers
def inspect_wav(data: bytes) -> tuple[float, int]:
    """Validate a 16-bit PCM WAV and return (seconds, sample_rate)."""
    if len(data) > MAX_AUDIO_BYTES:
        raise STTError("That recording is too large.", 413)
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getcomptype() != "NONE":
                raise STTError("Audio must be 16-bit PCM WAV.", 415)
            rate, frames = w.getframerate(), w.getnframes()
    except (wave.Error, EOFError):
        raise STTError("That is not a readable WAV recording.", 415) from None
    seconds = frames / float(rate or 1)
    if seconds > MAX_AUDIO_SECONDS + 1:
        raise STTError(f"Recordings are limited to {MAX_AUDIO_SECONDS} seconds.", 413)
    return seconds, rate


def _decode_float32(data: bytes):
    """WAV bytes -> mono float32 numpy array at the file's sample rate (only the local engine needs numpy)."""
    import numpy as np

    with wave.open(io.BytesIO(data), "rb") as w:
        ch, rate = w.getnchannels(), w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if rate != 16000:  # faster-whisper expects 16 kHz
        n = int(len(pcm) * 16000 / rate)
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


# --------------------------------------------------------------------------------------------- local engine
class LocalWhisper:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._model: Any = None
        self._model_name = ""
        self._timer: threading.Timer | None = None
        self.state = "idle"  # idle | downloading | loading | ready | error
        self.message = ""
        self._worker: threading.Thread | None = None

    # -- introspection (no heavy imports)
    @staticmethod
    def installed() -> bool:
        return importlib.util.find_spec("faster_whisper") is not None

    def status(self, wanted: str) -> dict[str, Any]:
        return {
            "installed": self.installed(),
            "downloaded": self._downloaded(wanted) if self.installed() else False,
            "loaded": self._model is not None,
            "loaded_model": self._model_name or None,
            "state": self.state,
            "message": self.message,
        }

    @staticmethod
    def _downloaded(name: str) -> bool:
        """Is the model already in the Hugging Face cache? Checked on disk so that merely opening Settings never
        imports the (large) inference libraries."""
        if os.path.isdir(name):
            return True
        repo = _MODEL_REPOS.get(name)
        if not repo:
            return False
        hub = os.environ.get("HF_HUB_CACHE") or os.path.join(
            os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub"
        )
        snaps = os.path.join(hub, "models--" + repo.replace("/", "--"), "snapshots")
        try:
            return any(os.path.exists(os.path.join(snaps, d, "model.bin")) for d in os.listdir(snaps))
        except OSError:
            return False

    # -- lifecycle
    def _create(self, name: str):
        from faster_whisper import WhisperModel

        threads = max(1, min(4, (os.cpu_count() or 2) // 2 or 1))
        return WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=True)

    def unload(self) -> None:
        with self._lock:
            self._model, self._model_name = None, ""
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if self.state == "ready":
                self.state = "idle"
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
        """Download (first time) and load the model in the background so the first dictation is fast."""
        if not self.installed():
            raise STTError(
                "Local Whisper is not installed on the server. Run: backend/.venv/bin/pip install faster-whisper",
                501,
            )
        with self._lock:
            if self._worker and self._worker.is_alive():
                return self.status(name)
            self.state, self.message = "downloading", f"Downloading '{name}' (first time only)…"

            def work() -> None:
                try:
                    from faster_whisper.utils import download_model

                    download_model(name)
                    with self._lock:
                        self.state, self.message = "loading", "Loading the model…"
                        self._model = self._create(name)
                        self._model_name = name
                        self.state, self.message = "ready", "Ready."
                except Exception as exc:  # network, disk space, bad model name…
                    with self._lock:
                        self.state, self.message = "error", f"{type(exc).__name__}: {str(exc)[:300]}"

            self._worker = threading.Thread(target=work, name="stt-prepare", daemon=True)
            self._worker.start()
        return self.status(name)

    def transcribe(self, wav: bytes, name: str, language: str, keep_s: int) -> str:
        if not self.installed():
            raise STTError(
                "Local Whisper is not installed on the server. Run: backend/.venv/bin/pip install faster-whisper",
                501,
            )
        with self._lock:
            if self._worker and self._worker.is_alive():
                raise STTError(f"The '{name}' model is still being prepared. Try again in a moment.", 409)
            if self._model is None or self._model_name != name:
                if not self._downloaded(name):
                    raise STTError(
                        f"The '{name}' model is not downloaded yet. Open Settings → Voice and press “Download model”.",
                        412,
                    )
                self.state, self.message = "loading", "Loading the model…"
                try:
                    self._model, self._model_name = self._create(name), name
                except Exception as exc:
                    self.state, self.message = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
                    raise STTError("The speech model could not be loaded. See Settings → Voice.", 500) from None
                self.state, self.message = "ready", "Ready."
            audio = _decode_float32(wav)
            segments, _info = self._model.transcribe(
                audio,
                language=language or None,
                beam_size=1,  # greedy decoding: noticeably cheaper on CPU, fine for dictation
                condition_on_previous_text=False,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
            )
            text = " ".join(s.text.strip() for s in segments).strip()
            self._arm_unload(keep_s)
        return text


LOCAL = LocalWhisper()


# --------------------------------------------------------------------------------------------- cloud engines
def _http_error(vendor: str, exc: Exception) -> STTError:
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None)
    if code in (401, 403):
        return STTError(f"{vendor} rejected the API key.", 502)
    if code == 429:
        return STTError(f"{vendor} is rate-limiting requests. Try again shortly.", 502)
    if code:
        return STTError(f"{vendor} returned an error ({code}).", 502)
    return STTError(f"Could not reach {vendor}.", 502)


def _require_key(provider: str, stored: dict[str, Any]) -> str:
    key, _src = registry.resolve_key(provider, stored)
    if not key or key == registry.LOCAL_PLACEHOLDER_KEY:
        raise STTError(f"Add your {registry.SPECS[provider].label} API key on the AI model tab first.", 412)
    return key


def _openai(wav: bytes, model: str, language: str, stored: dict[str, Any]) -> str:
    key = _require_key("openai", stored)
    base = registry.resolved_base_url("openai", stored).rstrip("/")
    data: dict[str, str] = {"model": model, "response_format": "json"}
    if language:
        data["language"] = language.split("-")[0]
    try:
        r = transport.sync_client().post(
            f"{base}/audio/transcriptions",
            headers={"Authorization": f"Bearer {key}"},
            data=data,
            files={"file": ("speech.wav", wav, "audio/wav")},
            timeout=60.0,
        )
        r.raise_for_status()
        return str(r.json().get("text", "")).strip()
    except STTError:
        raise
    except Exception as exc:
        raise _http_error("OpenAI", exc) from None


def _gemini(wav: bytes, model: str, language: str, stored: dict[str, Any]) -> str:
    key = _require_key("gemini", stored)
    base = registry.resolved_base_url("gemini", stored).rstrip("/")
    if base.endswith("/openai"):
        base = base[: -len("/openai")]  # the native API lives next to the OpenAI-compatible one
    hint = f" The speech is in language code '{language}'." if language else ""
    body = {
        "contents": [
            {
                "parts": [
                    {"text": "Transcribe this audio verbatim. Reply with the transcript only, no commentary." + hint},
                    {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
                ]
            }
        ],
        "generationConfig": {"temperature": 0},
    }
    try:
        r = transport.sync_client().post(
            f"{base}/models/{model}:generateContent",
            headers={"x-goog-api-key": key},
            json=body,
            timeout=60.0,
        )
        r.raise_for_status()
        parts = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        return " ".join(str(p.get("text", "")).strip() for p in parts).strip()
    except STTError:
        raise
    except Exception as exc:
        raise _http_error("Google Gemini", exc) from None


# --------------------------------------------------------------------------------------------- entry point
def transcribe(wav: bytes, stored: dict[str, Any]) -> dict[str, Any]:
    """Blocking; call from a worker thread. Returns {text, engine, model, audio_seconds, elapsed_ms}."""
    seconds, _rate = inspect_wav(wav)
    if seconds < MIN_AUDIO_SECONDS:
        return {"text": "", "engine": None, "model": None, "audio_seconds": round(seconds, 2), "elapsed_ms": 0}
    cfg = settings_from(stored)
    engine = cfg["engine"]
    model = cfg["models"][engine]
    t0 = time.perf_counter()
    if engine == "local":
        text = LOCAL.transcribe(wav, model, cfg["language"], cfg["keep_loaded_s"])
    elif engine == "openai":
        text = _openai(wav, model, cfg["language"], stored)
    else:
        text = _gemini(wav, model, cfg["language"], stored)
    return {
        "text": text,
        "engine": engine,
        "model": model,
        "audio_seconds": round(seconds, 2),
        "elapsed_ms": int((time.perf_counter() - t0) * 1000),
    }


def public_view(stored: dict[str, Any]) -> dict[str, Any]:
    cfg = settings_from(stored)
    engines = []
    for eid, meta in ENGINES.items():
        item = {"id": eid, **{k: v for k, v in meta.items()}}
        if eid in ("openai", "gemini"):
            key, src = registry.resolve_key(eid, stored)
            item["has_key"] = bool(key)
            item["key_source"] = src
        engines.append(item)
    return {
        "engine": cfg["engine"],
        "model": cfg["models"][cfg["engine"]],
        "models": cfg["models"],
        "language": cfg["language"],
        "silence_ms": cfg["silence_ms"],
        "max_seconds": cfg["max_seconds"],
        "keep_loaded_s": cfg["keep_loaded_s"],
        "engines": engines,
        "local": LOCAL.status(cfg["models"]["local"]),
    }

"""Built-in embeddings: the Pacteus server embeds memories itself (ONNX via `fastembed`), so memory search needs no model server.

LM Studio / Ollama / OpenAI / Claude / ... are only used for the chat model. Every built-in model here produces the 768-d
vectors the pgvector column requires, and the default is the same nomic-embed-text-v1.5 model LM Studio used before, so
existing memories stay comparable.

Footprint: nothing is imported or loaded until the first embedding. The model is unloaded `keep_loaded_s` seconds after its
last use (0 = right away). ONNX runs on at most 2 CPU threads."""
from __future__ import annotations

import asyncio
import gc
import importlib.util
import logging
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BUILTIN = "builtin"
DEFAULT_MODEL = "nomic-ai/nomic-embed-text-v1.5-Q"
DEFAULT_KEEP_LOADED_S = 120
THREADS = 2

# model id -> where fastembed keeps it (HF repo + onnx file) and what to tell the user
MODELS: dict[str, dict[str, Any]] = {
    "nomic-ai/nomic-embed-text-v1.5-Q": {
        "label": "Nomic Embed v1.5, quantized (recommended)",
        "repo": "nomic-ai/nomic-embed-text-v1.5",
        "file": "onnx/model_quantized.onnx",
        "size_mb": 130,
        "note": "English, small and fast. Same model family LM Studio used, so existing memories stay comparable.",
    },
    "nomic-ai/nomic-embed-text-v1.5": {
        "label": "Nomic Embed v1.5, full precision",
        "repo": "nomic-ai/nomic-embed-text-v1.5",
        "file": "onnx/model.onnx",
        "size_mb": 520,
        "note": "English. Slightly more accurate than the quantized one, four times the size.",
    },
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": {
        "label": "Multilingual MPNet (about 50 languages)",
        "repo": "Xenova/paraphrase-multilingual-mpnet-base-v2",
        "file": "onnx/model.onnx",
        "size_mb": 1000,
        "note": "Understands many languages, including Urdu. Largest of the three; uses the most memory.",
    },
}


class EmbedderError(RuntimeError):
    pass


def model_dir() -> Path:
    base = os.environ.get("PACTEUS_MODEL_DIR")
    root = Path(base) if base else Path.home() / ".local" / "share" / "pacteus" / "models"
    return root / "embeddings"


class LocalEmbedder:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._model: Any = None
        self._model_name = ""
        self._timer: threading.Timer | None = None
        self._worker: threading.Thread | None = None
        self._auto_tried: set[str] = set()
        self.state = "idle"  # idle | downloading | ready | error
        self.message = ""

    # ---- introspection (never imports fastembed)
    @staticmethod
    def installed() -> bool:
        return importlib.util.find_spec("fastembed") is not None

    @staticmethod
    def downloaded(model: str) -> bool:
        meta = MODELS.get(model)
        if not meta:
            return False
        snap = model_dir() / f"models--{meta['repo'].replace('/', '--')}" / "snapshots"
        return snap.is_dir() and any(snap.glob(f"*/{meta['file']}"))

    def status(self, model: str) -> dict[str, Any]:
        return {
            "installed": self.installed(),
            "downloaded": self.downloaded(model),
            "loaded": self._model is not None,
            "loaded_model": self._model_name or None,
            "state": self.state,
            "message": self.message,
        }

    # ---- lifecycle
    def unload(self) -> None:
        with self._lock:
            self._model, self._model_name = None, ""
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

    def _create(self, model: str) -> Any:
        from fastembed import TextEmbedding

        d = model_dir()
        d.mkdir(parents=True, exist_ok=True)
        return TextEmbedding(model_name=model, cache_dir=str(d), threads=THREADS)

    def prepare(self, model: str) -> dict[str, Any]:
        """Download the model in the background (first time only)."""
        if model not in MODELS:
            raise EmbedderError(f"Unknown built-in embedding model '{model}'.")
        if not self.installed():
            raise EmbedderError("Built-in memory search is not installed. Run: backend/.venv/bin/pip install fastembed")
        with self._lock:
            if self._worker and self._worker.is_alive():
                return self.status(model)
            self.state, self.message = "downloading", f"Downloading {MODELS[model]['label']} (first time only)…"

            def work() -> None:
                try:
                    self._create(model)  # constructing it fetches the files
                    with self._lock:
                        self.state, self.message = "ready", "Ready."
                except Exception as exc:
                    with self._lock:
                        self.state, self.message = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
                    logger.warning("Embedding model download failed: %s", exc)

            self._worker = threading.Thread(target=work, name="embed-prepare", daemon=True)
            self._worker.start()
        return self.status(model)

    # ---- embedding (blocking; call from a worker thread or sync code)
    def embed(self, texts: list[str], model: str, keep_s: int = DEFAULT_KEEP_LOADED_S) -> list[list[float]]:
        if not self.installed():
            raise EmbedderError("Built-in memory search is not installed (pip install fastembed).")
        if model not in MODELS:
            raise EmbedderError(f"Unknown built-in embedding model '{model}'.")
        with self._lock:
            if self._worker and self._worker.is_alive():
                raise EmbedderError("The built-in embedding model is still downloading.")
            if not self.downloaded(model):
                if model not in self._auto_tried:  # fetch it once on its own; the Settings button retries
                    self._auto_tried.add(model)
                    self.prepare(model)
                    raise EmbedderError("The built-in embedding model is downloading; memory search is keyword-only until it finishes.")
                raise EmbedderError("The built-in embedding model is not downloaded. Settings > AI model > Memory search > Download.")
            if self._model is None or self._model_name != model:
                self._model, self._model_name = self._create(model), model
            try:
                vecs = [[float(x) for x in v] for v in self._model.embed(texts)]
            finally:
                self._arm_unload(keep_s)
        return vecs


LOCAL = LocalEmbedder()


async def aembed(texts: list[str], model: str, keep_s: int = DEFAULT_KEEP_LOADED_S) -> list[list[float]]:
    return await asyncio.to_thread(LOCAL.embed, texts, model, keep_s)

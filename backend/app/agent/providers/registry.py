"""Model-vendor catalog and the live runtime selection (which vendor, model, endpoint, key).

Design notes (resource footprint):
- Every vendor is reached through the OpenAI-compatible Chat Completions / Embeddings wire format that is already a
  dependency. No vendor SDKs (anthropic, google-genai, mistralai, ollama) are imported, so selecting a different
  vendor costs no extra memory or import time.
- The selection lives in one immutable `LLMRuntime` snapshot held in memory. LLM calls read that snapshot; the database is
  consulted at startup, after a change in Settings, and at most once every `_REFRESH_SECONDS` (so other processes such as the
  Temporal worker pick changes up) - never once per request.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from app.agent.providers import text_profile
from app.config import settings

logger = logging.getLogger(__name__)

Kind = Literal["local", "cloud"]
_REFRESH_SECONDS = 30.0
LOCAL_PLACEHOLDER_KEY = "local"  # OpenAI-style clients insist on a non-empty key even for local servers


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    kind: Kind
    base_url: str
    default_model: str
    needs_key: bool
    key_env: str | None  # PACTEUS_<...> variable that can supply the key
    # Embeddings must be 768-d (pgvector column). Only vendors that can return that natively are listed.
    embeddings: bool
    embedding_model: str | None
    embedding_dimensions_param: bool  # vendor accepts `dimensions` so we can ask for 768 explicitly
    structured: Literal["native", "prompted"]  # JSON-schema response_format vs schema-in-prompt
    sampling: Literal["local", "cloud"]  # local: Unsloth-style top_k etc; cloud: temperature + max_tokens only
    models_style: Literal["openai", "anthropic"] = "openai"
    note: str = ""


SPECS: dict[str, ProviderSpec] = {
    "lmstudio": ProviderSpec(
        id="lmstudio", label="LM Studio", kind="local",
        base_url="http://localhost:1234/v1", default_model="qwen3.5-4b", needs_key=False, key_env=None,
        embeddings=True, embedding_model="text-embedding-nomic-embed-text-v1.5", embedding_dimensions_param=False,
        structured="native", sampling="local",
        note="Runs on your machine. Nothing leaves it.",
    ),
    "ollama": ProviderSpec(
        id="ollama", label="Ollama", kind="local",
        base_url="http://localhost:11434/v1", default_model="qwen3:4b", needs_key=False, key_env=None,
        embeddings=True, embedding_model="nomic-embed-text", embedding_dimensions_param=False,
        structured="native", sampling="local",
        note="Runs on your machine. Nothing leaves it.",
    ),
    "openai": ProviderSpec(
        id="openai", label="OpenAI", kind="cloud",
        base_url="https://api.openai.com/v1", default_model="gpt-4.1-mini", needs_key=True, key_env="openai_api_key",
        embeddings=True, embedding_model="text-embedding-3-small", embedding_dimensions_param=True,
        structured="native", sampling="cloud",
        note="Prompts, including activity context, are sent to OpenAI.",
    ),
    "anthropic": ProviderSpec(
        id="anthropic", label="Claude (Anthropic)", kind="cloud",
        base_url="https://api.anthropic.com/v1", default_model="claude-haiku-5-5", needs_key=True,
        key_env="anthropic_api_key", embeddings=False, embedding_model=None, embedding_dimensions_param=False,
        structured="prompted", sampling="cloud", models_style="anthropic",
        note="Prompts are sent to Anthropic. Memory search is handled by this server, not by Claude.",
    ),
    "gemini": ProviderSpec(
        id="gemini", label="Google Gemini", kind="cloud",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai", default_model="gemini-2.5-flash",
        needs_key=True, key_env="gemini_api_key", embeddings=True, embedding_model="gemini-embedding-001",
        embedding_dimensions_param=True, structured="prompted", sampling="cloud",
        note="Prompts are sent to Google.",
    ),
    "mistral": ProviderSpec(
        id="mistral", label="Mistral", kind="cloud",
        base_url="https://api.mistral.ai/v1", default_model="mistral-small-latest", needs_key=True,
        key_env="mistral_api_key", embeddings=False, embedding_model=None, embedding_dimensions_param=False,
        structured="prompted", sampling="cloud",
        note="Prompts are sent to Mistral. Memory search is handled by this server, not by Mistral.",
    ),
    "openrouter": ProviderSpec(
        id="openrouter", label="OpenRouter", kind="cloud",
        base_url="https://openrouter.ai/api/v1", default_model="openai/gpt-4o-mini", needs_key=True,
        key_env="openrouter_api_key", embeddings=False, embedding_model=None, embedding_dimensions_param=False,
        structured="prompted", sampling="cloud",
        note="One key for hundreds of models (model names look like vendor/model, for example anthropic/claude-haiku-4.5). "
             "Prompts are sent to OpenRouter and the model's own provider. Memory search is handled by this server.",
    ),
    "groq": ProviderSpec(
        id="groq", label="Groq", kind="cloud",
        base_url="https://api.groq.com/openai/v1", default_model="llama-3.3-70b-versatile", needs_key=True,
        key_env="groq_api_key", embeddings=False, embedding_model=None, embedding_dimensions_param=False,
        structured="prompted", sampling="cloud",
        note="Very fast open models (Llama, Qwen, GPT-OSS). Llama 4 Scout/Maverick can read images. "
             "Prompts are sent to Groq. Memory search is handled by this server.",
    ),
}
DEFAULT_PROVIDER = "lmstudio"
BUILTIN_EMBEDDINGS = "builtin"  # the Pacteus server embeds memories itself; no model server involved


@dataclass(frozen=True)
class LLMRuntime:
    """Resolved, immutable selection. `api_key` fields are secrets: never log or serialise this object."""

    provider: str
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)
    embedding_provider: str | None = None  # None = embeddings off
    embedding_base_url: str = ""
    embedding_model: str = ""
    embedding_api_key: str = field(default="", repr=False)
    embedding_keep_loaded_s: int = 120  # built-in embedder only
    version: int = 0
    loaded_at: float = 0.0
    # What "Tune for this model" measured for the chat model (see text_profile.py); None = use the app's defaults.
    text_profile: dict[str, Any] | None = field(default=None, repr=False, compare=False)

    @property
    def spec(self) -> ProviderSpec:
        return SPECS[self.provider]

    @property
    def embedding_spec(self) -> ProviderSpec | None:
        return SPECS[self.embedding_provider] if self.embedding_provider in SPECS else None  # None: off or built-in

    @property
    def fingerprint(self) -> tuple[str, str, str, str]:
        """Cache key for built clients/models; contains a key digest, not the key."""
        digest = hashlib.blake2s(self.api_key.encode(), digest_size=6).hexdigest() if self.api_key else ""
        return (self.provider, self.base_url, self.model, digest)


# --------------------------------------------------------------------------- resolution
def _env_key(spec: ProviderSpec) -> str | None:
    val = getattr(settings, spec.key_env, None) if spec.key_env else None
    return (val or "").strip() or None


def resolve_key(provider: str, stored: dict[str, Any]) -> tuple[str, str]:
    """-> (key, source) with source in env | saved | none. Env wins over a saved key."""
    spec = SPECS[provider]
    env = _env_key(spec)
    if env:
        return env, "env"
    saved = str((stored.get("providers", {}).get(provider, {}) or {}).get("api_key") or "").strip()
    if saved:
        return saved, "saved"
    if not spec.needs_key:
        return (settings.llm_api_key if provider == "lmstudio" and settings.llm_api_key else LOCAL_PLACEHOLDER_KEY), "none"
    return "", "none"


def _provider_cfg(stored: dict[str, Any], provider: str) -> dict[str, Any]:
    return (stored.get("providers", {}) or {}).get(provider, {}) or {}


def resolved_base_url(provider: str, stored: dict[str, Any]) -> str:
    cfg = _provider_cfg(stored, provider)
    custom = str(cfg.get("base_url") or "").strip()
    if custom:
        return custom.rstrip("/")
    if provider == "lmstudio":
        return settings.llm_base_url.rstrip("/")  # keeps the old PACTEUS_LLM_BASE_URL working
    return SPECS[provider].base_url.rstrip("/")


def resolved_model(provider: str, stored: dict[str, Any]) -> str:
    cfg = _provider_cfg(stored, provider)
    custom = str(cfg.get("model") or "").strip()
    if custom:
        return custom
    return settings.llm_model if provider == "lmstudio" else SPECS[provider].default_model


def effective_embedding_provider(stored: dict[str, Any], chat_provider: str) -> str | None:
    """Which engine embeds memories. The default is the built-in one, so no model server is needed for memory search,
    whichever chat vendor is selected. A vendor's own embedding API is used only when chosen explicitly."""
    choice = str(stored.get("embedding_provider") or "auto")
    if choice == "off":
        return None
    if choice in SPECS and SPECS[choice].embeddings:
        return choice
    return BUILTIN_EMBEDDINGS


def build_runtime(stored: dict[str, Any] | None = None, *, version: int = 0) -> LLMRuntime:
    stored = stored or {}
    provider = str(stored.get("provider") or settings.llm_backend or DEFAULT_PROVIDER)
    if provider not in SPECS:
        logger.warning("Unknown LLM provider %r; falling back to %s", provider, DEFAULT_PROVIDER)
        provider = DEFAULT_PROVIDER
    key, _ = resolve_key(provider, stored)
    emb = effective_embedding_provider(stored, provider)
    builtin = emb == BUILTIN_EMBEDDINGS
    emb_cfg = _provider_cfg(stored, emb) if emb and not builtin else {}
    emb_key = resolve_key(emb, stored)[0] if emb and not builtin else ""
    emb_model = ""
    if builtin:
        from app.agent.providers.local_embedder import DEFAULT_MODEL, MODELS

        emb_model = str(stored.get("builtin_embedding_model") or "")
        if emb_model not in MODELS:
            emb_model = DEFAULT_MODEL
    elif emb:
        emb_model = str(emb_cfg.get("embedding_model") or "").strip() or (
            settings.embedding_model if emb == "lmstudio" else (SPECS[emb].embedding_model or "")
        )
    model = resolved_model(provider, stored)
    return LLMRuntime(
        provider=provider,
        base_url=resolved_base_url(provider, stored),
        model=model,
        text_profile=text_profile.get(stored, provider, model),
        api_key=key,
        embedding_provider=emb,
        embedding_base_url=resolved_base_url(emb, stored) if emb and not builtin else "",
        embedding_model=emb_model,
        embedding_api_key=emb_key,
        embedding_keep_loaded_s=max(0, int(stored.get("builtin_embedding_keep_loaded_s", 120) or 0)),
        version=version,
        loaded_at=time.monotonic(),
    )


# --------------------------------------------------------------------------- live snapshot
_lock = threading.Lock()
_runtime: LLMRuntime | None = None
_version = 0


def _load_stored() -> dict[str, Any] | None:
    """Read the saved selection. Imported lazily to avoid a models <-> providers import cycle."""
    from app.infrastructure.db import SessionLocal
    from app.infrastructure.models import LLMConfig

    with SessionLocal() as db:
        row = db.get(LLMConfig, "default")
        return dict(row.config or {}) if row else {}


def get_runtime() -> LLMRuntime:
    """Current selection (cheap: a memory read; refreshed from the DB at most every 30s)."""
    global _runtime, _version
    rt = _runtime
    now = time.monotonic()
    if rt is not None and (now - rt.loaded_at) < _REFRESH_SECONDS:
        return rt
    with _lock:
        rt = _runtime
        if rt is not None and (time.monotonic() - rt.loaded_at) < _REFRESH_SECONDS:
            return rt
        try:
            stored = _load_stored()
        except Exception as exc:  # DB down / table missing: keep the last good selection, else env defaults
            logger.debug("LLM config refresh skipped: %s", exc)
            stored = None
        if stored is None:
            _runtime = replace(rt, loaded_at=time.monotonic()) if rt is not None else build_runtime({}, version=_version)
        else:
            new = build_runtime(stored, version=_version)
            if rt is None or new.fingerprint != rt.fingerprint or (new.embedding_provider, new.embedding_model) != (rt.embedding_provider, rt.embedding_model):
                _version += 1
                new = replace(new, version=_version)
            else:
                new = replace(new, version=rt.version)
            _runtime = new
        return _runtime


def apply_stored(stored: dict[str, Any]) -> LLMRuntime:
    """Make a freshly saved selection live immediately (called by the Settings API)."""
    global _runtime, _version
    with _lock:
        _version += 1
        _runtime = build_runtime(stored, version=_version)
        return _runtime


def reset_runtime_for_tests() -> None:
    global _runtime
    with _lock:
        _runtime = None


def replace_for_probe(base: LLMRuntime, provider: str, base_url: str, key: str, model: str) -> LLMRuntime:
    """Runtime for a one-off connection test (unsaved key/endpoint)."""
    return replace(base, provider=provider, base_url=base_url, api_key=key, model=model)

"""Read/update the saved model-vendor selection. API keys are write-only: they are stored, never returned."""
from __future__ import annotations

from copy import deepcopy
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from app.agent.providers import local_embedder, registry, text_profile
from app.agent.providers.registry import SPECS, ProviderSpec
from app.infrastructure.models import LLMConfig
from app.permissions.service import record_audit


class LLMConfigError(ValueError):
    pass


def _row(db: Session) -> LLMConfig:
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
        db.flush()
    return row


def load_stored(db: Session) -> dict[str, Any]:
    row = db.get(LLMConfig, "default")
    return deepcopy(row.config) if row and row.config else {}


def _hint(key: str) -> str:
    return f"…{key[-4:]}" if len(key) >= 8 else "set"


def catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": s.id,
            "label": s.label,
            "kind": s.kind,
            "default_base_url": s.base_url,
            "default_model": s.default_model,
            "needs_key": s.needs_key,
            "supports_embeddings": s.embeddings,
            "default_embedding_model": s.embedding_model,
            "note": s.note,
        }
        for s in SPECS.values()
    ]


def public_view(db: Session) -> dict[str, Any]:
    """Everything the Settings screen needs, with no secrets."""
    stored = load_stored(db)
    rt = registry.build_runtime(stored)
    providers: dict[str, Any] = {}
    for pid, spec in SPECS.items():
        key, source = registry.resolve_key(pid, stored)
        has_key = bool(key) and (spec.needs_key)
        providers[pid] = {
            "model": registry.resolved_model(pid, stored),
            "base_url": registry.resolved_base_url(pid, stored),
            "embedding_model": (stored.get("providers", {}).get(pid, {}) or {}).get("embedding_model")
            or (None if not spec.embeddings else (spec.embedding_model if pid != "lmstudio" else registry.settings.embedding_model)),
            "has_key": has_key,
            "key_source": source if has_key else "none",
            "key_hint": _hint(key) if has_key else None,
        }
    builtin_model = rt.embedding_model if rt.embedding_provider == registry.BUILTIN_EMBEDDINGS else (
        stored.get("builtin_embedding_model") if stored.get("builtin_embedding_model") in local_embedder.MODELS else local_embedder.DEFAULT_MODEL
    )
    return {
        "provider": rt.provider,
        "model": rt.model,
        "adapt_text_to_model": stored.get("adapt_text_to_model") is not False,
        "text_tuning": text_profile.summary(text_profile.peek(stored, rt.provider, rt.model)),
        "builtin_embedding": {
            "model": builtin_model,
            "models": [{"id": k, **{f: v[f] for f in ("label", "size_mb", "note")}} for k, v in local_embedder.MODELS.items()],
            "keep_loaded_s": int(stored.get("builtin_embedding_keep_loaded_s", local_embedder.DEFAULT_KEEP_LOADED_S) or 0),
            **local_embedder.LOCAL.status(builtin_model),
        },
        "embedding_provider_choice": str(stored.get("embedding_provider") or "auto"),
        "embedding_provider": rt.embedding_provider,  # what "auto" resolved to; None = off
        "embedding_model": rt.embedding_model,
        "embedding_dim": registry.settings.embedding_dim,
        "providers": providers,
    }


def _clean_url(value: str) -> str:
    v = value.strip().rstrip("/")
    if not v:
        return ""
    u = urlparse(v)
    if u.scheme not in {"http", "https"} or not u.netloc:
        raise LLMConfigError("Base URL must start with http:// or https://")
    return v


def update(db: Session, changes: dict[str, Any], actor: str = "user") -> dict[str, Any]:
    """Apply a partial update. Keys: provider, model, base_url, api_key (""=clear), embedding_provider, embedding_model.

    `model`/`base_url`/`api_key` apply to `provider` (the one being selected, else the current one)."""
    row = _row(db)
    cfg = deepcopy(row.config or {})
    cfg.setdefault("providers", {})

    target = changes.get("provider") or cfg.get("provider") or registry.settings.llm_backend or registry.DEFAULT_PROVIDER
    if target not in SPECS:
        raise LLMConfigError(f"Unknown provider '{target}'. Choose one of: {', '.join(SPECS)}")
    spec: ProviderSpec = SPECS[target]
    pcfg = dict(cfg["providers"].get(target, {}) or {})
    audit: dict[str, Any] = {"provider": target}

    if "provider" in changes and changes["provider"]:
        cfg["provider"] = target
    if changes.get("model") is not None:
        pcfg["model"] = str(changes["model"]).strip()
        audit["model"] = pcfg["model"] or "(default)"
    if changes.get("base_url") is not None:
        pcfg["base_url"] = _clean_url(str(changes["base_url"]))
        audit["base_url"] = pcfg["base_url"] or "(default)"
    if changes.get("api_key") is not None:
        key = str(changes["api_key"]).strip()
        if key:
            pcfg["api_key"] = key
        else:
            pcfg.pop("api_key", None)
        audit["api_key"] = "set" if key else "cleared"  # the value itself is never audited
    cfg["providers"][target] = pcfg

    if changes.get("embedding_provider") is not None:
        choice = str(changes["embedding_provider"]).strip() or "auto"
        if choice not in {"auto", "off", registry.BUILTIN_EMBEDDINGS, *[i for i, s in SPECS.items() if s.embeddings]}:
            raise LLMConfigError(f"'{choice}' cannot provide 768-dimension embeddings. Choose auto, built-in, off, or one that supports them.")
        cfg["embedding_provider"] = choice
        audit["embedding_provider"] = choice
    if changes.get("embedding_model") is not None:
        emb = registry.effective_embedding_provider(cfg, cfg.get("provider") or registry.DEFAULT_PROVIDER)
        if emb == registry.BUILTIN_EMBEDDINGS:
            name = str(changes["embedding_model"]).strip() or local_embedder.DEFAULT_MODEL
            if name not in local_embedder.MODELS:
                raise LLMConfigError(f"Unknown built-in embedding model '{name}'. Choose one of: {', '.join(local_embedder.MODELS)}")
            cfg["builtin_embedding_model"] = name
            audit["embedding_model"] = name
        elif emb:
            ecfg = dict(cfg["providers"].get(emb, {}) or {})
            ecfg["embedding_model"] = str(changes["embedding_model"]).strip()
            cfg["providers"][emb] = ecfg
            audit["embedding_model"] = ecfg["embedding_model"] or "(default)"

    if changes.get("adapt_text_to_model") is not None:
        cfg["adapt_text_to_model"] = bool(changes["adapt_text_to_model"])
        audit["adapt_text_to_model"] = cfg["adapt_text_to_model"]

    if changes.get("embedding_keep_loaded_s") is not None:
        try:
            cfg["builtin_embedding_keep_loaded_s"] = max(0, min(3600, int(changes["embedding_keep_loaded_s"])))
        except (TypeError, ValueError):
            raise LLMConfigError("embedding_keep_loaded_s must be a number of seconds") from None
        audit["embedding_keep_loaded_s"] = cfg["builtin_embedding_keep_loaded_s"]

    # A cloud vendor without a key is allowed to be *saved* (the user can add the key next), but not silently activated.
    row.config = cfg
    db.flush()
    record_audit(db, "llm.config_updated", actor=actor, target="llm_config", allowed=True, details=audit)
    db.commit()
    registry.apply_stored(cfg)
    return public_view(db)

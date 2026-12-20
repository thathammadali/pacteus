"""The assistant's own settings and its running summary of the user, in llm_config.config["agent"]."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers import config_service
from app.infrastructure.models import LLMConfig

DEFAULTS: dict[str, Any] = {
    "autonomy": "undo",  # undo: do it and show Undo | ask: approval cards per Settings > Permissions
    "memory": True,  # the after-each-reply memory pass and chat-history index
    "max_steps": 5,
    "mentor": {"enabled": True, "notify": True, "bubble": True, "speak": True, "phone": True},
    # web search: used only when the records and the model's own knowledge are not enough (see web.py)
    "web": {"enabled": True, "provider": "duckduckgo", "url": "", "key": ""},
}
WEB_PROVIDERS = ("duckduckgo", "brave", "tavily", "searxng")


def load(db: Session) -> dict[str, Any]:
    raw = config_service.load_stored(db).get("agent") or {}
    out = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS or k in ("about", "about_updated_at", "mentor_skips")}}
    out["mentor"] = {**DEFAULTS["mentor"], **(raw.get("mentor") or {})}
    out["web"] = {**DEFAULTS["web"], **(raw.get("web") or {})}
    if out["web"]["provider"] not in WEB_PROVIDERS:
        out["web"]["provider"] = "duckduckgo"
    if out["autonomy"] not in ("undo", "ask"):
        out["autonomy"] = "undo"
    out["max_steps"] = max(2, min(10, int(out.get("max_steps") or 5)))
    return out


def save(db: Session, patch: dict[str, Any]) -> dict[str, Any]:
    stored = config_service.load_stored(db)
    cur = dict(stored.get("agent") or {})
    for k, v in patch.items():
        if k == "mentor" and isinstance(v, dict):
            cur["mentor"] = {**(cur.get("mentor") or {}), **{mk: bool(mv) for mk, mv in v.items() if mk in DEFAULTS["mentor"]}}
        elif k == "web" and isinstance(v, dict):
            w = dict(cur.get("web") or {})
            if "enabled" in v:
                w["enabled"] = bool(v["enabled"])
            if v.get("provider") in WEB_PROVIDERS:
                w["provider"] = v["provider"]
            if "url" in v:
                w["url"] = str(v["url"] or "").strip()[:300]
            if v.get("key"):  # write-only: an empty value keeps the saved key; clear_key removes it
                w["key"] = str(v["key"]).strip()[:300]
            if v.get("clear_key"):
                w["key"] = ""
            cur["web"] = w
        elif k in DEFAULTS or k in ("about", "about_updated_at"):
            cur[k] = v
    stored["agent"] = cur
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()
    return load(db)

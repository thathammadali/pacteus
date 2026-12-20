"""/api/v1/agent: how the assistant behaves (autonomy, memory, mentor channels), its summary of the user, and what the
mentor currently notices."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.core import settings as agent_settings
from app.infrastructure.db import get_db, utc_now
from app.infrastructure.models import MemoryItem
from app.permissions.service import record_audit

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class MentorIn(BaseModel):
    enabled: bool | None = None
    notify: bool | None = None
    bubble: bool | None = None
    speak: bool | None = None
    phone: bool | None = None


class WebIn(BaseModel):
    enabled: bool | None = None
    provider: str | None = None
    url: str | None = Field(default=None, max_length=300)
    key: str | None = Field(default=None, max_length=300, description="write-only")
    clear_key: bool = False


class AgentSettingsIn(BaseModel):
    autonomy: str | None = Field(default=None, description="undo (do it, show Undo) | ask (approval cards)")
    memory: bool | None = None
    about: str | None = Field(default=None, max_length=1500)
    mentor: MentorIn | None = None
    web: WebIn | None = None


def _view(cfg: dict[str, Any]) -> dict[str, Any]:
    out = {k: cfg.get(k) for k in ("autonomy", "memory", "mentor", "about", "about_updated_at")}
    w = dict(cfg.get("web") or {})
    out["web"] = {"enabled": w.get("enabled", True), "provider": w.get("provider", "duckduckgo"), "url": w.get("url", ""), "has_key": bool(w.get("key"))}
    return out


@router.get("/settings")
def get_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    return _view(agent_settings.load(db))


@router.put("/settings")
def put_settings(body: AgentSettingsIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if body.autonomy is not None:
        if body.autonomy not in ("undo", "ask"):
            raise HTTPException(status_code=400, detail="autonomy must be undo or ask")
        patch["autonomy"] = body.autonomy
    if body.memory is not None:
        patch["memory"] = body.memory
    if body.about is not None:
        patch["about"] = body.about.strip()
        patch["about_updated_at"] = utc_now().isoformat()
    if body.mentor is not None:
        patch["mentor"] = {k: v for k, v in body.mentor.model_dump().items() if v is not None}
    if body.web is not None:
        patch["web"] = {k: v for k, v in body.web.model_dump().items() if v is not None}
    cfg = agent_settings.save(db, patch)
    record_audit(db, "agent.settings_updated", actor="user", target="agent", allowed=True,
                 details={k: ({kk: vv for kk, vv in v.items() if kk != "key"} if isinstance(v, dict) else v) for k, v in patch.items() if k != "about"})
    db.commit()
    return _view(cfg)


@router.get("/mentor")
def mentor_view(db: Session = Depends(get_db)) -> dict[str, Any]:
    """What the mentor notices right now, most pressing first (nothing is sent by looking)."""
    from app.mentor.signals import detect

    snap, sig = detect(db)
    return {"summary": snap.describe(), "signals": [{"key": s.key, "kind": s.kind, "priority": round(s.priority), "facts": s.facts, "ask": s.ask, "praise": s.praise} for s in sig[:20]]}


@router.post("/mentor/check-in")
async def mentor_check_in(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Let the mentor look now (outside its usual rhythm). It may still decide there is nothing worth saying."""
    from app.mentor import engine

    iv = await engine.tick(db, force=True)
    db.commit()
    return {"sent": iv is not None, "message": iv.message if iv is not None else None}


@router.delete("/memory/{memory_id}")
def forget_memory(memory_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.memory import knowledge_index

    m = db.get(MemoryItem, memory_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Not found")
    m.status, m.valid_until = "archived", utc_now()
    knowledge_index.delete_entity_embedding(db, entity_type="memory", entity_id=m.id)
    record_audit(db, "memory.forgotten", actor="user", target=m.id, allowed=True)
    db.commit()
    return {"forgotten": memory_id}


class MemoryEditIn(BaseModel):
    statement: str = Field(min_length=1, max_length=500)


@router.patch("/memory/{memory_id}")
def edit_memory(memory_id: str, body: MemoryEditIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Correct a memory: the new wording replaces it (the old one is kept as superseded history)."""
    from app.memory import service as memory_svc

    m = db.get(MemoryItem, memory_id)
    if m is None or m.status != "active":
        raise HTTPException(status_code=404, detail="Not found")
    new, _ = memory_svc.add_memory(db, category=m.category, statement=body.statement.strip(), basis="user_stated", action="update", target_id=m.id)
    record_audit(db, "memory.edited", actor="user", target=new.id, allowed=True)
    db.commit()
    return {"id": new.id, "statement": new.statement}

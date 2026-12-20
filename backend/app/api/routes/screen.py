"""Screen assistant (/api/v1/screen): settings, vision model list, and one decision per screenshot.

The desktop app captures the screen (Screenpipe) and performs the click or draws the cursor; this server only decides the
next step, so it works when the server runs on another machine. Screenshots are held in memory for the request and are
never stored or logged."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.providers import config_service
from app.infrastructure.db import get_db
from app.infrastructure.models import LLMConfig
from app.infrastructure.telemetry import get_or_create_settings
from app.permissions.service import record_audit
from app.screen import assistant, ground, profile as model_profile, tune, vision

router = APIRouter(prefix="/api/v1/screen", tags=["screen"])


class ScreenConfigIn(BaseModel):
    control: str | None = Field(default=None, description="off | ask | auto")
    vision_provider: str | None = Field(default=None, description="auto | lmstudio | ollama | openai | anthropic | gemini | mistral | openrouter | groq")
    vision_model: str | None = Field(default=None, description="'' = the provider's chat model")
    max_steps: int | None = None
    confirm_sensitive: bool | None = None
    refine_pointing: bool | None = Field(default=None, description="Double-check a guessed position with a grid and a zoomed crop")
    adapt_to_model: bool | None = Field(default=None, description="Use what the tuning run measured for the vision model")


class ScreenModelsIn(BaseModel):
    provider: str = Field(description="Vendor to list models for")


class ScreenElement(BaseModel):
    role: str = ""
    text: str = ""
    x: float
    y: float
    w: float
    h: float


class ScreenStepIn(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    image_b64: str = Field(min_length=100, description="JPEG or PNG of the screen, base64")
    mime: str = "image/jpeg"
    width: int = Field(gt=0, le=8192)
    height: int = Field(gt=0, le=8192)
    elements: list[ScreenElement] = Field(default_factory=list, max_length=200, description="Clickable elements, bounds as 0..1 of the screenshot")
    history: list[dict[str, Any]] = Field(default_factory=list, max_length=40)
    step: int = Field(default=0, ge=0)
    app: str = Field(default="", max_length=120)
    window: str = Field(default="", max_length=240)


def _fail(exc: assistant.ScreenError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.get("/config")
def get_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    # `private_apps` lets the desktop app skip a screenshot of those apps before anything is uploaded.
    return {**assistant.public_view(config_service.load_stored(db)), "private_apps": list(get_or_create_settings(db).denied_apps or [])}


@router.put("/config")
def put_config(body: ScreenConfigIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    stored = config_service.load_stored(db)
    try:
        new = assistant.merge_update(stored, body.model_dump(exclude_none=True))
    except assistant.ScreenError as exc:
        raise _fail(exc) from None
    before = assistant.settings_from(stored)
    stored["screen_assistant"] = new
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()
    record_audit(
        db, "screen_assistant.config_updated", actor="user", target="llm_config", allowed=True,
        details={"control": new["control"], "previous_control": before["control"], "vision_provider": new["vision_provider"],
                 "vision_model": new["vision_model"] or "(default)"},
    )
    db.commit()
    return assistant.public_view(stored)


@router.post("/models")
async def list_vision_models(body: ScreenModelsIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Models a vendor offers, with the ones that look able to read images first. Nothing is saved."""
    stored = config_service.load_stored(db)
    if body.provider not in config_service.SPECS:
        raise HTTPException(status_code=400, detail=f"Unknown provider '{body.provider}'")
    try:
        return {"ok": True, "provider": body.provider, "models": await vision.list_models(body.provider, stored)}
    except assistant.ScreenError as exc:
        return {"ok": False, "provider": body.provider, "models": [], "error": str(exc)}


@router.post("/step")
async def next_step(body: ScreenStepIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Look at one screenshot and return the single next step (see `assistant.plan_step`)."""
    stored = config_service.load_stored(db)
    cfg = assistant.settings_from(stored)
    mode = assistant.effective_mode(cfg["control"], body.goal)

    denied = list(get_or_create_settings(db).denied_apps or [])
    hit = assistant.is_blocked_app(body.app, body.window, denied)
    if hit:
        raise HTTPException(status_code=403, detail=f"Pacteus does not look at '{hit}' (it is on your private-apps list).")

    if body.step >= cfg["max_steps"]:
        out = assistant._out("tell", say=f"I've used my {cfg['max_steps']} steps. Tell me what to do next, or raise the limit in Settings.",
                             mode=mode, finished=True)
        return {**out, "step": body.step, "max_steps": cfg["max_steps"]}

    v = assistant.resolve_vision(stored)
    prof = vision.active_profile(stored, v["provider"], v["model"])
    # Send the size this model reads best (measured by "Tune for this model"); positions are fractions, so nothing else changes.
    image_b64, image_mime, sw, sh = vision.prepare(body.image_b64, body.mime, (prof or {}).get("max_side"))
    if not sw or not sh:
        sw, sh = body.width, body.height
    elements = assistant.clean_elements([e.model_dump() for e in body.elements])
    user_text = assistant.build_user_text(
        goal=body.goal, mode=mode["mode"], width=sw, height=sh, elements=elements,
        history=body.history, app=body.app, window=body.window, step=body.step, max_steps=cfg["max_steps"],
    )
    try:
        raw, info = await vision.look(stored, system=assistant.SYSTEM_PROMPT, user_text=user_text, image_b64=image_b64, mime=image_mime)
    except assistant.ScreenError as exc:
        raise _fail(exc) from None

    out = assistant.plan_step(
        raw, control=cfg["control"], goal=body.goal, width=sw, height=sh, elements=elements,
        app=body.app, window=body.window, confirm_sensitive=cfg["confirm_sensitive"], coord=(prof or {}).get("coord"),
    )
    refined = "skipped"
    first = (out["x"], out["y"])
    targeted = out["x"] is not None and out["action"] in {"point", "click", "double_click", "right_click", "type"}
    method = (prof or {}).get("pointing") or "verify"  # measured: "direct" = the model's own position is good enough
    if cfg["refine_pointing"] and targeted and not out["from_element"] and method != "direct":
        (out["x"], out["y"]), refined = await ground.refine(
            stored, image_b64=image_b64, target=out["label"], goal=body.goal, point=(out["x"], out["y"]), strategy=method,
        )
        out["x"], out["y"] = round(min(max(out["x"], 0.0), 1.0), 4), round(min(max(out["y"], 0.0), 1.0), 4)
    if targeted:
        ground.save_debug(image_b64, first, (out["x"], out["y"]), f"label={out['label']!r} goal={body.goal!r} check={refined}")
    record_audit(
        db, "screen_assistant.step", actor="screen_assistant", target=(body.app or "screen")[:80], allowed=True,
        details={"action": out["action"], "label": out["label"], "mode": out["mode"], "confirm": out["confirm"], "step": body.step,
                 "typed_chars": len(out["text"]) if out["action"] == "type" else 0, "model": info["model"]},
    )
    db.commit()
    return {**out, "step": body.step, "max_steps": cfg["max_steps"], "model": info["model"], "latency_ms": info["latency_ms"], "check": refined,
            "tuned": prof is not None, "image": f"{sw}x{sh}"}


# ----------------------------------------------------------------------------------------------- tuning for a model
@router.get("/tune")
def tune_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Progress of the measurement that is running (or the last one), plus what is stored for the current vision model."""
    stored = config_service.load_stored(db)
    v = assistant.resolve_vision(stored)
    return {**tune.status(), "model": v["model"], "provider": v["provider"],
            "profile": model_profile.summary(model_profile.get(stored, v["provider"], v["model"]))}


@router.post("/tune")
async def tune_start(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Measure the current vision model on generated test screens (about 20-30 looks) and remember what works best."""
    stored = config_service.load_stored(db)
    v = assistant.resolve_vision(stored)
    if not v["ready"]:
        raise HTTPException(status_code=412, detail=f"Add your {v['provider_label']} API key on the AI model tab first.")
    return {**tune.start(), "model": v["model"], "provider": v["provider"]}


@router.post("/tune/cancel")
def tune_cancel() -> dict[str, Any]:
    return tune.cancel()


@router.delete("/tune")
def tune_forget(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Forget what was measured for the current vision model (the defaults apply again)."""
    stored = config_service.load_stored(db)
    v = assistant.resolve_vision(stored)
    removed = model_profile.forget(stored, v["provider"], v["model"])
    row = db.get(LLMConfig, "default")
    if removed and row is not None:
        row.config = stored
        db.commit()
    return {"removed": removed}

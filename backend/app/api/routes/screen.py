"""Screen assistant (/api/v1/screen): settings, vision model list, and one decision per screenshot.

The desktop app captures the screen (Screenpipe) and performs the click or draws the cursor; this server only decides the
next step, so it works when the server runs on another machine. Screenshots are held in memory for the request and are
never stored or logged."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.providers import config_service
from app.config import settings
from app.infrastructure.db import get_db
from app.infrastructure.models import LLMConfig
from app.infrastructure.telemetry import get_or_create_settings
from app.permissions.service import record_audit
from app.screen import assistant, ground, intervention, profile as model_profile, tune, vision
from app.screen.integrations import engine as integ_engine, loader as integ_loader, schema as integ_schema

router = APIRouter(prefix="/api/v1/screen", tags=["screen"])


class ScreenConfigIn(BaseModel):
    control: str | None = Field(default=None, description="off | ask | auto")
    vision_provider: str | None = Field(default=None, description="auto | lmstudio | ollama | openai | anthropic | gemini | mistral | openrouter | groq")
    vision_model: str | None = Field(default=None, description="'' = the provider's chat model")
    max_retries: int | None = Field(default=None, description="Failed tries (not steps) before giving up")
    integrations: bool | None = Field(default=None, description="Use app integrations (shortcuts and commands) where one exists")
    disabled_integrations: list[str] | None = Field(default=None, description="Integration ids switched off")
    integration_commands: bool | None = Field(default=None, description="Let integrations you added run programs")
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
    retry: int = Field(default=0, ge=0, description="How many tries of this task have failed so far")
    app: str = Field(default="", max_length=120)
    window: str = Field(default="", max_length=240)
    control_for_task: str | None = Field(default=None, description="ask | auto: control is Off, but the user said yes for this task")


def _task_control(cfg: dict[str, Any], requested: str | None) -> dict[str, Any]:
    """Desktop control Off in Settings, and the user answered "yes, do it this time" on the desktop: this task may act.
    It never lowers a setting, and it only lasts for the task (the desktop sends it with each request of that task)."""
    if requested in ("ask", "auto") and cfg.get("control") not in ("ask", "auto"):
        return {**cfg, "control": requested}
    return cfg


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


async def _until_disconnected(request: Request, work: Any) -> Any:
    """Run `work` (a coroutine) but give up the moment the caller hangs up (Stop, or a new request replaced this one), so a
    cancelled step does not keep the vision model busy for another half minute."""
    task = asyncio.ensure_future(work)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.25)
            if done:
                return task.result()
            if await request.is_disconnected():
                task.cancel()
                raise HTTPException(status_code=499, detail="Cancelled by the caller.")
    finally:
        if not task.done():
            task.cancel()


@router.post("/step")
async def next_step(body: ScreenStepIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Look at one screenshot and return the single next step (see `assistant.plan_step`)."""
    stored = config_service.load_stored(db)
    cfg = _task_control(assistant.settings_from(stored), body.control_for_task)
    mode = assistant.effective_mode(cfg["control"], body.goal)

    denied = list(get_or_create_settings(db).denied_apps or [])
    hit = assistant.is_blocked_app(body.app, body.window, denied)
    if hit:
        raise HTTPException(status_code=403, detail=f"Pacteus does not look at '{hit}' (it is on your private-apps list).")

    if body.step >= assistant.HARD_STEP_CAP:
        out = assistant._out("tell", say="This has taken a very long time, so I stopped. Tell me what to do next.", mode=mode, finished=True)
        return {**out, "step": body.step}

    v = assistant.resolve_vision(stored)
    prof = vision.active_profile(stored, v["provider"], v["model"])
    hints = ""
    if cfg["integrations"]:
        hints = integ_engine.hints_for(body.app, body.window, body.goal, disabled=set(cfg["disabled_integrations"]))
    # Send the size this model reads best (measured by "Tune for this model"); positions are fractions, so nothing else changes.
    image_b64, image_mime, sw, sh = vision.prepare(body.image_b64, body.mime, (prof or {}).get("max_side"))
    if not sw or not sh:
        sw, sh = body.width, body.height
    elements = assistant.clean_elements([e.model_dump() for e in body.elements])
    user_text = assistant.build_user_text(
        goal=body.goal, mode=mode["mode"], width=sw, height=sh, elements=elements,
        history=body.history, app=body.app, window=body.window, step=body.step, retry=body.retry, hints=hints,
    )

    async def work() -> tuple[dict[str, Any], dict[str, Any], str, tuple, tuple]:
        raw, info = await vision.look(stored, system=assistant.SYSTEM_PROMPT, user_text=user_text, image_b64=image_b64, mime=image_mime)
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
        return out, info, refined, first, (targeted,)

    try:
        out, info, refined, first, (targeted,) = await _until_disconnected(request, work())
    except assistant.ScreenError as exc:
        raise _fail(exc) from None
    if targeted:
        ground.save_debug(image_b64, first, (out["x"], out["y"]), f"label={out['label']!r} goal={body.goal!r} check={refined}")
    record_audit(
        db, "screen_assistant.step", actor="screen_assistant", target=(body.app or "screen")[:80], allowed=True,
        details={"action": out["action"], "label": out["label"], "mode": out["mode"], "confirm": out["confirm"], "step": body.step,
                 "typed_chars": len(out["text"]) if out["action"] == "type" else 0, "model": info["model"], "hints": bool(hints)},
    )
    db.commit()
    return {**out, "step": body.step, "model": info["model"], "latency_ms": info["latency_ms"], "check": refined,
            "tuned": prof is not None, "image": f"{sw}x{sh}", "hints": bool(hints)}


# ----------------------------------------------------------------------------------------------- app integrations
class ScreenPlanIn(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    app: str = Field(default="", max_length=120, description="The app that was in front before Pacteus opened")
    window: str = Field(default="", max_length=240)
    platform: str = Field(default="linux", description="linux | windows | macos")
    control_for_task: str | None = Field(default=None, description="ask | auto: control is Off, but the user said yes for this task")
    session: str | None = Field(default=None, max_length=64, description="Continue an agent plan: the session the last answer gave")
    results: list[dict[str, Any]] = Field(default_factory=list, max_length=30, description="What the desktop's steps did: {title, ok, result}")


class ScreenInterveneIn(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    current_goal: str = Field(default="", max_length=1000)
    progress: list[str] = Field(default_factory=list, max_length=30, description="What has been done so far, newest last")
    queued: list[str] = Field(default_factory=list, max_length=20)


class IntegrationCheckIn(BaseModel):
    text: str = Field(min_length=1, max_length=250_000, description="The content of an integration file")
    filename: str = Field(default="integration.yaml", max_length=120)


def _text_provider() -> Any:
    from app.agent.providers.pydantic_ai_provider import PydanticAIProvider

    return PydanticAIProvider()


@router.post("/plan")
async def plan_task(body: ScreenPlanIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """What to do before (or instead of) looking at the screen. Empty steps = look.

    1. The whole request matches an app integration's phrases: its shortcuts, at once, no model.
    2. Otherwise the agent (app/screen/agent.py) checks the connected tool servers (MCP), the app's actions, a script, and
       the screen, in that order, and can use memory. It may ask the desktop to report back (`session`, `resume`).
    3. If no model is available: the integration planner as before."""
    stored = config_service.load_stored(db)
    cfg = _task_control(assistant.settings_from(stored), body.control_for_task)
    denied = list(get_or_create_settings(db).denied_apps or [])
    if assistant.is_blocked_app(body.app, body.window, denied):
        return {"integration": None, "steps": [], "source": "none", "notes": [], "mode": "show"}
    platform = body.platform if body.platform in integ_schema.PLATFORMS else "linux"
    teach = assistant.classify_intent(body.goal)["intent"] == "teach"
    ctx = integ_engine.Ctx(
        goal=body.goal, app=body.app, window=body.window, platform=platform,
        control=cfg["control"], confirm_sensitive=cfg["confirm_sensitive"], allow_commands=cfg["integration_commands"],
        enabled=cfg["integrations"], disabled=frozenset(cfg["disabled_integrations"]), teach=teach,
        mcp=_mcp_view(db),
    )
    plan: dict[str, Any] | None = None
    agent_on = (settings.chat_engine or "agent").lower() == "agent"
    mcp_fits = False
    if agent_on:
        from app.agent.core import mcp_tools

        try:  # a connected tool server that fits the request comes before shortcuts (checked without starting anything)
            mcp_fits = bool(mcp_tools.rank(await mcp_tools.catalog(db, start_missing=False), f"{body.goal} {body.app}", limit=1))
        except Exception:  # noqa: BLE001
            mcp_fits = False
    if not body.session and not mcp_fits:
        quick = await integ_engine.make_plan(ctx, provider_factory=None)
        if quick.get("source") == "phrases" and quick.get("steps"):
            plan = quick
    if plan is None and agent_on and not assistant._TERMINALS.search(f"{body.app} {body.window}"):
        from app.identity import service as identity_svc
        from app.screen import agent as screen_agent

        tz = identity_svc.get_or_create_profile(db).timezone or "UTC"
        plan = await _until_disconnected(request, screen_agent.plan(
            db, goal=body.goal, app=body.app, window=body.window, platform=platform, cfg={**cfg, "teach": teach}, provider=_text_provider(),
            session_id=body.session, results=body.results, tz_name=tz))
    if plan is None:
        plan = await _until_disconnected(request, integ_engine.make_plan(ctx, provider_factory=_text_provider))
    record_audit(
        db, "screen_assistant.plan", actor="screen_assistant", target=(body.app or "screen")[:80], allowed=True,
        details={"integration": (plan.get("integration") or {}).get("id"), "steps": len(plan["steps"]), "source": plan["source"], "used": plan.get("used", [])[:10]},
    )
    db.commit()
    return plan


@router.post("/intervene")
async def intervene(body: ScreenInterveneIn, request: Request) -> dict[str, Any]:
    """A message arrived while a task is running: stop, replace, adapt or queue it (see app/screen/intervention.py)."""
    return await _until_disconnected(
        request, intervention.decide(body.message, body.current_goal, body.progress, body.queued, provider_factory=_text_provider)
    )


def _mcp_view(db: Session) -> dict[str, dict[str, Any]]:
    """What the planner may use of the MCP servers: which are switched on, and (once started) which tools they have."""
    from app.mcp import store as mcp_store
    from app.mcp.manager import manager as mcp_manager

    data = mcp_store.load(db)
    out: dict[str, dict[str, Any]] = {}
    for name, s in data["servers"].items():
        tools = mcp_manager.cached_tools(name)
        out[name] = {"enabled": s.enabled, "policy": data["policy"].get(name), "tools": {t.name: t.read_only for t in tools} if tools is not None else None}
    return out


@router.get("/integrations")
def list_integrations(db: Session = Depends(get_db)) -> dict[str, Any]:
    cfg = assistant.settings_from(config_service.load_stored(db))
    reg = integ_loader.load_all()
    off = set(cfg["disabled_integrations"])
    items = [{**integ_engine.summary(l), "enabled": l.integration.id not in off} for l in reg.items.values()]
    return {"enabled": cfg["integrations"], "commands_allowed": cfg["integration_commands"], "folder": str(integ_loader.user_dir()),
            "items": items, "problems": reg.problems}


@router.post("/integrations/check")
def check_integration(body: IntegrationCheckIn) -> dict[str, Any]:
    """Validate the text of an integration file without installing it. Returns every problem, or a summary when it is fine."""
    try:
        integ = integ_loader.parse_text(body.text, body.filename)
    except integ_loader.IntegrationError as exc:
        return {"ok": False, "problems": exc.problems}
    runs = integ.launch is not None or any(o.kind() in ("exec", "launch") for a in integ.actions.values() for o in a.steps)
    return {"ok": True, "id": integ.id, "name": integ.name, "actions": list(integ.actions), "runs_programs": runs, "problems": []}


@router.get("/integrations/schema")
def integration_schema() -> dict[str, Any]:
    return integ_schema.json_schema()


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

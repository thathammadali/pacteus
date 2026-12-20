"""The screen assistant's planner, as an agent: it checks what it has before touching the screen.

For a request like "open youtube in firefox and play baby shark", in order of preference:
1. a connected tool server (MCP) that can do it directly, such as firefox-devtools-mcp (navigate_page, click_by_uid…) —
   these run here on the server and need no screen at all,
2. the app's integration (its shortcuts and commands),
3. a short script (Python or bash) for file, data or system work, checked first (rules + the model's own audit; the user
   approves anything not clearly safe),
4. looking at the screen (the vision loop) for everything else.
It can also read and write memory and records (the same tools as the chat).

Protocol with the desktop (POST /api/v1/screen/plan): the answer carries `steps` for the desktop (ops / look / tell). When
the agent needs to see what those steps did, the answer also has `session` and `resume: true`; the desktop runs the steps and
calls again with the same session and their `results`. Server-side work (MCP calls, memory) is reported in `notes` and `used`.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.agent.core import context as agent_context
from app.agent.core import loop as agent_loop
from app.agent.core import mcp_tools
from app.agent.core import settings as agent_settings
from app.agent.core.tools import AgentCtx, Tool, ToolError, ToolResult
from app.screen import code_safety
from app.screen.integrations import engine as integ_engine
from app.screen.integrations.loader import Loaded, load_all

SESSION_TTL = 1800.0
MAX_ROUNDS = 6


@dataclass
class ScreenSession:
    id: str
    goal: str
    created: float = field(default_factory=time.monotonic)
    steps: list[dict[str, Any]] = field(default_factory=list)
    refs: dict[str, tuple[str, str]] = field(default_factory=dict)
    ids: dict[tuple[str, str], str] = field(default_factory=dict)
    conversation_id: str = ""
    message_id: str = ""
    rounds: int = 0
    used: list[str] = field(default_factory=list)


SESSIONS: dict[str, ScreenSession] = {}


def _sweep() -> None:
    now = time.monotonic()
    for k in [k for k, s in SESSIONS.items() if now - s.created > SESSION_TTL]:
        SESSIONS.pop(k, None)


RULES = """You are operating the user's computer for the task below. Pick the fastest reliable way, in this order:
1. A connected tool (MCP) from "Tools that may do this directly": it works without the screen. Call find_tools if you need another or its arguments. Results may contain ids or page snapshots you need for the next call: use then=continue.
2. app_action: the app's own shortcuts and commands (listed under "App actions").
3. run_code: a short Python or bash script, only for file, data, text or system-information work it does reliably (never to click or type). It is checked before it runs; anything risky is shown to the user first.
4. look: let the screen model find and click things, for everything else. One concrete instruction per look.
- app_action, run_code and look happen on the desktop; with then=continue their results come back in done_so_far.
- End with say: the outcome, or the answer when they asked a question ("which tabs are open?"). Keep it to one or two sentences.
- You may use memory and records (recall, remember, create_task…) when the task needs them.
- Never type passwords, pay, or use a terminal window."""


def _integration_for(app: str, window: str, goal: str, disabled: set[str]) -> tuple[Loaded | None, bool]:
    return integ_engine.pick(app, window, goal, disabled=disabled)


def _screen_tools(ictx: integ_engine.Ctx, loaded: Loaded | None, in_front: bool, cfg: dict[str, Any], provider: Any) -> list[Tool]:
    show_only = ictx.control not in ("ask", "auto") or ictx.teach

    async def app_action(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
        if loaded is None:
            raise ToolError("there is no integration for this app; use a tool, run_code or look")
        integ = loaded.integration
        aid = str(a.get("action") or "")
        if aid not in integ.actions:
            raise ToolError(f"{integ.name} has no action '{aid}'. Actions: {', '.join(integ.actions)}")
        act = integ.actions[aid]
        given = a.get("params") if isinstance(a.get("params"), dict) else {k: v for k, v in a.items() if k != "action"}
        vals: dict[str, str] = {}
        for n, p in act.params.items():
            if n in given and str(given[n]).strip():
                vals[n] = integ_engine.normalize_param(n, p, given[n])
            elif p.default is not None:
                vals[n] = integ_engine.normalize_param(n, p, p.default)
            elif p.required:
                raise ToolError(f"'{n}' is missing")
        try:
            step = integ_engine._step_for(loaded, aid, vals, ictx, ictx.goal)
        except (integ_engine.ParamError, PermissionError, ValueError) as exc:
            raise ToolError(f"{act.title}: {exc}") from exc
        if not in_front and step.get("needs_focus") and not any(s.get("action") == "launch" for s in ctx.desktop):
            launch = integ_engine._launch_step(loaded, ictx) if integ.launch else None
            if launch is None:
                raise ToolError(f"{integ.name} is not in front; use look to switch to it first")
            ctx.desktop.append(launch)
        if show_only:
            ctx.desktop.append({"kind": "tell", "say": step["tip"], "title": step["title"]})
        else:
            ctx.desktop.append(step)
        return ToolResult(f"On the desktop: {step['title']}", label=f"{integ.name}: {step['title']}", data={"desktop": True})

    async def look(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
        goal = str(a.get("goal") or a.get("instruction") or "").strip()
        if not goal:
            raise ToolError("say what to do on the screen")
        ctx.desktop.append(integ_engine._look(goal, ictx.goal))
        return ToolResult(f"On the screen: {goal}", label=f"Looking at the screen: {goal[:60]}", data={"desktop": True})

    async def run_code(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
        code = str(a.get("code") or "").strip()
        lang = str(a.get("language") or "python").lower()
        lang = {"py": "python", "python3": "python", "sh": "bash", "shell": "bash"}.get(lang, lang)
        why = str(a.get("why") or "Run a script").strip()[:120]
        if lang not in ("python", "bash"):
            raise ToolError("language must be python or bash")
        if not code:
            raise ToolError("give the code")
        if show_only:
            raise ToolError("desktop control is set to show only; describe the steps instead")
        v = await code_safety.check(code, lang, ictx.goal, provider)
        if not v.run:
            return ToolResult(f"Not run: {v.reason}. Do it another way or tell the user.", ok=False, label=f"Did not run a script: {v.reason}")
        ask = v.ask or ictx.control == "ask"
        preview = "\n".join(code.splitlines()[:14])
        ctx.desktop.append({
            "kind": "ops", "action": "code", "title": why, "needs_focus": False, "confirm": ask, "expect": {}, "tip": why,
            "say": (f"{why}. Run this {lang} script? ({v.reason})\n{preview}" if ask else f"{why} (a short {lang} script)."),
            "ops": [{"op": "code", "language": lang, "code": code, "timeout": int(a.get("timeout") or 120)}],
        })
        return ToolResult(f"On the desktop: {lang} script ({'the user approves first: ' + v.reason if ask else 'checked: ' + v.reason})",
                          label=f"Script: {why}" + (" (asks you first)" if ask else ""), data={"desktop": True})

    async def say(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
        text = str(a.get("text") or "").strip()
        if not text:
            raise ToolError("give the text")
        ctx.desktop.append({"kind": "tell", "say": text[:600], "title": "Done"})
        ctx.extras["said"] = text
        return ToolResult("Told the user.", data={"desktop": True, "final": True})

    tools = [
        Tool("look", "do something on the screen by looking at it (the vision model clicks and types)", {"goal": "one concrete instruction"}, "screen", look, frozenset({"screen"})),
        Tool("run_code", "run a short script on the user's computer for file/data/system work", {"language": "python|bash", "code": "the script", "why": "what it does, short"}, "screen", run_code, frozenset({"screen"})),
        Tool("say", "tell the user the outcome or the answer", {"text": "one or two sentences"}, "screen", say, frozenset({"screen"})),
    ]
    if loaded is not None:
        tools.insert(0, Tool("app_action", f"use one of {loaded.integration.name}'s own actions (shortcuts/commands)", {"action": "action id", "params?": "object"}, "screen", app_action, frozenset({"screen"})))
    return tools


def _capabilities_text(ctx: AgentCtx, goal: str, app: str, window: str, control: str, loaded: Loaded | None, in_front: bool, ranked: list[mcp_tools.McpTool], memory: str) -> str:
    out = [f"Task: {goal}", f"In front: {app or 'unknown'}{(' — ' + window[:120]) if window else ''}",
           f"Desktop control: {'show only (do not act; tell them what to do)' if control not in ('ask', 'auto') else 'ask before each action' if control == 'ask' else 'automatic'}"]
    if loaded is not None:
        integ = loaded.integration
        out.append(f"App actions for {integ.name}{'' if in_front else ' (not in front: it will be opened first)'} (use app_action):\n" + integ_engine._catalog(integ))
    else:
        out.append("App actions: none for this app.")
    if ranked:
        out.append("Tools that may do this directly (use_tool):\n" + "\n".join(t.line() for t in ranked))
    else:
        servers = mcp_tools.server_lines(ctx.db)
        out.append("Tools that may do this directly: none matched." + (f" Servers on: {'; '.join(servers)} (find_tools to search)." if servers else " No tool servers are on."))
    if memory:
        out.append(memory)
    return "\n\n".join(out)


async def plan(db: Session, *, goal: str, app: str, window: str, platform: str, cfg: dict[str, Any], provider: Any,
               session_id: str | None = None, results: list[dict[str, Any]] | None = None, tz_name: str = "UTC") -> dict[str, Any] | None:
    """-> a plan for the desktop, or None when the agent could not be used (the caller falls back to the old planner)."""
    from app.chat import service as chat_svc
    from app.infrastructure.models import Message
    from app.memory import service as memory_svc

    _sweep()
    sess = SESSIONS.get(session_id or "") if session_id else None
    if sess is None:
        sess = ScreenSession(id=uuid.uuid4().hex, goal=goal)
        SESSIONS[sess.id] = sess
    for r in results or []:
        sess.steps.append({"tool": "desktop", "args": {"step": str(r.get("title") or "")[:120]}, "result": ("ok: " if r.get("ok", True) else "failed: ") + str(r.get("result") or "")[:1500],
                           "ok": bool(r.get("ok", True)), "label": None})
    sess.rounds += 1
    acfg = agent_settings.load(db)
    disabled = set(cfg.get("disabled_integrations") or [])
    loaded, in_front = _integration_for(app, window, goal, disabled) if cfg.get("integrations", True) else (None, False)
    ictx = integ_engine.Ctx(goal=goal, app=app, window=window, platform=platform, control=cfg["control"], confirm_sensitive=cfg["confirm_sensitive"],
                            allow_commands=cfg["integration_commands"], enabled=cfg["integrations"], disabled=frozenset(disabled),
                            teach=bool(cfg.get("teach")))

    def make_message() -> tuple[str, str]:
        if not sess.message_id:
            conv, _ = chat_svc.ensure_daily_conversation(db)
            m = Message(conversation_id=conv.id, role="user", message_type="user", content=f"(screen assistant) {goal}",
                        metadata_json={"kind": "screen_task", "channel": "screen"})
            db.add(m)
            db.flush()
            sess.conversation_id, sess.message_id = conv.id, m.id
        return sess.conversation_id, sess.message_id

    ctx = AgentCtx(db=db, tz_name=tz_name, surface="screen", conversation_id=sess.conversation_id, message_id=sess.message_id,
                   autonomy=acfg["autonomy"], refs=sess.refs, _ids=sess.ids, on_need_message=make_message)
    try:
        catalog = await mcp_tools.catalog(db)
    except Exception:  # noqa: BLE001
        catalog = []
    ranked = mcp_tools.rank(catalog, f"{goal} {app}", limit=8)
    mem_lines = []
    try:
        mem_lines = [m["statement"] for m in memory_svc.search_memories(db, goal, limit=4)]
    except Exception:  # noqa: BLE001
        pass
    about = agent_context.about_block(ctx, acfg.get("about"))
    memory = "\n".join(x for x in ((f"About the user: {about}" if about else ""), ("Memories that may matter: " + "; ".join(mem_lines)) if mem_lines else "") if x)
    know = _capabilities_text(ctx, goal, app, window, cfg["control"], loaded, in_front, ranked, memory)

    used: list[str] = []

    def on_step(event: str, label: str, detail: str | None) -> None:
        if event == "done" and detail and label not in ("Deciding what to do", "Looking at the results"):
            used.append(detail)

    try:
        res = await agent_loop.run(ctx, provider, message=goal, context_text=know, history=[], extra_tools=_screen_tools(ictx, loaded, in_front, cfg, provider),
                                   extra_rules=RULES, max_steps=4, on_step=on_step, prior=sess.steps) if sess.rounds <= MAX_ROUNDS else None
    except Exception:  # noqa: BLE001 - no model: the old planner takes over
        return None
    if res is None:
        return {"integration": None, "steps": [{"kind": "tell", "say": "That took too many rounds; stopping here.", "title": "Stopped"}], "source": "agent",
                "notes": [], "mode": "do", "session": sess.id, "resume": False, "used": []}
    if res.failed and not res.steps:
        return None
    sess.steps = res.steps
    sess.used.extend(u for u in used if u not in sess.used)
    steps = ctx.desktop
    # continue after the desktop steps when the model asked to see their results (its last step said then=continue)
    wants_more = bool(steps) and not ctx.extras.get("said") and _last_then_continue(res)
    if not steps:
        # everything happened here (MCP, memory): tell the outcome
        said = ctx.extras.get("said")
        if not said:
            texts = [str(s["result"]) for s in res.steps if s.get("kind") == "mcp" and s.get("ok")]
            said = (texts[-1][:600] if texts else "Done.") if res.steps else ""
        if said:
            steps = [{"kind": "tell", "say": said, "title": "Done"}]
    meta = None
    if loaded is not None:
        integ = loaded.integration
        meta = {"id": integ.id, "name": integ.name, "trusted": loaded.trusted, "match": {"apps": integ.match.apps, "windows": integ.match.windows}, "has_launch": integ.launch is not None}
    notes = ["; ".join(used)] if used else []
    mode = "show" if (cfg["control"] not in ("ask", "auto") or cfg.get("teach")) else "do"
    if not wants_more:
        SESSIONS.pop(sess.id, None)
    return {"integration": meta, "steps": steps[: integ_engine.MAX_PLAN_STEPS], "source": "agent", "notes": notes, "mode": mode,
            "session": sess.id, "resume": wants_more, "used": used}


def _last_then_continue(res: agent_loop.LoopResult) -> bool:
    return res.last_then == "continue"

"""Turns "open a new tab, go to youtube.com and open the first video" into steps, using an app integration where one exists.

Order of preference, fastest first:
  1. the whole request matches an action's `phrases`                     -> no AI model involved at all
  2. a text model maps the request onto the integration's actions        -> one short call, then shortcuts and commands
  3. whatever must be found on screen                                    -> `look` steps, done by the vision loop with the app's notes
Every step that presses keys or types is re-checked here with the same guards the vision loop uses (allowed keys, no typing
into secret fields or terminals, sensitive things confirmed), whoever wrote the integration."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from app.mcp import policy as mcp_policy
from app.screen import assistant
from app.screen.integrations.loader import Loaded, load_all
from app.screen.integrations.schema import Action, Integration, Param, PLACEHOLDER

log = logging.getLogger("pacteus.screen")

MAX_PLAN_STEPS = 10
URL_MAX = 500


class ParamError(ValueError):
    pass


# --------------------------------------------------------------------------------------------- values
_URL_TAIL = ".,;:!?)\"'"


def normalize_param(name: str, p: Param, value: Any) -> str:
    v = " ".join(str(value if value is not None else "").split()).strip().strip("\"'`“”‘’")
    if not v:
        if p.default is not None:
            v = p.default
        else:
            raise ParamError(f"'{name}' is empty")
    if any(ord(c) < 32 for c in v):
        raise ParamError(f"'{name}' has control characters")
    if p.type == "text":
        if len(v) > 300:
            raise ParamError(f"'{name}' is too long")
        return v
    if p.type == "number":
        try:
            n = float(v.replace(",", ""))
        except ValueError:
            raise ParamError(f"'{name}' must be a number") from None
        return str(int(n)) if n == int(n) else str(n)
    if p.type == "choice":
        for c in p.choices:
            if c.lower() == v.lower():
                return c
        raise ParamError(f"'{name}' must be one of: {', '.join(p.choices)}")
    # url
    v = v.rstrip(_URL_TAIL) if not v.lower().startswith("about:") else v
    if re.fullmatch(r"about:[a-z0-9-]+(?:\?[\w=&.-]+)?", v, re.I):
        return v.lower() if "?" not in v else v
    if " " in v or len(v) > URL_MAX:
        raise ParamError(f"'{name}' is not a web address")
    if "://" not in v:
        v = "https://" + v
    parts = urlsplit(v)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        raise ParamError(f"'{name}': only http and https addresses are used")
    if "." not in host and host != "localhost":
        raise ParamError(f"'{name}' is not a web address")
    return v


def _fill(text: str, values: dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


# --------------------------------------------------------------------------------------------- recognising the app
def _tokens(*texts: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", " ".join(texts).lower())}


def app_matches(integ: Integration, app: str, window: str) -> bool:
    a, w = (app or "").lower(), (window or "").lower()
    return any(t in a for t in integ.match.apps) or any(t in w for t in integ.match.windows)


def mentions_app(integ: Integration, goal: str) -> bool:
    g = (goal or "").lower()
    return any(re.search(rf"\b{re.escape(t)}\b", g) for t in integ.match.apps + [integ.name.lower()])


def pick(app: str, window: str, goal: str, *, disabled: set[str] | None = None) -> tuple[Loaded | None, bool]:
    """-> (integration, in_front). The app that is in front wins; otherwise one the request names that can be started."""
    reg = load_all()
    disabled = disabled or set()
    front = [l for l in reg.items.values() if l.integration.id not in disabled and app_matches(l.integration, app, window)]
    if front:
        return max(front, key=lambda l: max((len(t) for t in l.integration.match.apps if t in (app or "").lower()), default=0)), True
    named = [l for l in reg.items.values() if l.integration.id not in disabled and l.integration.launch and mentions_app(l.integration, goal)]
    return (named[0], False) if named else (None, False)


# --------------------------------------------------------------------------------------------- phrases
_LEAD = re.compile(
    r"^(?:(?:hey|ok|okay)[, ]+)?(?:pacteus[, ]+)?(?:please[, ]+)?(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|"
    r"i\s+(?:want|need|would\s+like|'d\s+like)\s+(?:you\s+)?to\s+|go\s+ahead\s+and\s+)?(?:please\s+)?",
    re.I,
)
_TAIL = re.compile(r"[\s.!?]*(?:\s+(?:please|for me|now))?[\s.!?]*$", re.I)
_SEQ = re.compile(r"\s*(?:,\s*)?(?:\band\s+then\b|\bthen\b|\bafter\s+that\b|\bafterwards\b|;)\s*", re.I)
_PARAM_RX = {"url": r"(?:https?://\S+|about:[\w-]+(?:\?\S*)?|[\w-]+(?:\.[\w-]+)+(?:[/?#]\S*)?)", "number": r"-?\d+(?:[.,]\d+)?"}


def clean_goal(goal: str) -> str:
    g = " ".join((goal or "").split())
    g = _LEAD.sub("", g, count=1)
    return _TAIL.sub("", g).strip()


def split_sequence(goal: str) -> list[str]:
    return [p for p in (clean_goal(s) for s in _SEQ.split(goal or "")) if p]


def _phrase_rx(action: Action, phrase: str) -> re.Pattern[str]:
    out, last = [], 0
    for m in PLACEHOLDER.finditer(phrase):
        out.append(re.escape(phrase[last:m.start()]).replace(r"\ ", r"\s+"))
        p = action.params.get(m.group(1))
        rx = _PARAM_RX.get(p.type if p else "text", r".+?")
        out.append(f"(?P<{m.group(1)}>{rx})")
        last = m.end()
    out.append(re.escape(phrase[last:]).replace(r"\ ", r"\s+"))
    return re.compile(rf"^(?:to\s+)?{''.join(out)}$", re.I)


def strip_app(integ: Integration, text: str) -> str:
    """'open a new tab in Firefox' -> 'open a new tab'."""
    names = "|".join(re.escape(n) for n in [integ.name.lower(), *integ.match.apps] + ["the browser", "browser", "the app", "the window"])
    t = re.sub(rf"\s+(?:in|on|with|using|inside)\s+(?:the\s+)?(?:{names})$", "", text, flags=re.I)
    return re.sub(rf"^(?:in|on|with|using|inside)\s+(?:the\s+)?(?:{names})[, ]+", "", t, flags=re.I)


def match_phrase(integ: Integration, text: str) -> tuple[str, dict[str, str]] | None:
    t = strip_app(integ, clean_goal(text))
    if not t:
        return None
    for aid, a in integ.actions.items():
        for ph in a.phrases:
            m = _phrase_rx(a, ph).match(t)
            if m:
                vals = {k: v for k, v in m.groupdict().items() if v}
                try:
                    return aid, {k: normalize_param(k, a.params[k], v) for k, v in vals.items()}
                except ParamError:
                    continue
    return None


# --------------------------------------------------------------------------------------------- steps
def _key_for(op_key: str | dict[str, str], platform: str) -> str:
    if isinstance(op_key, str):
        return assistant._norm_key(op_key)
    return assistant._norm_key(op_key.get(platform) or op_key.get("default") or next(iter(op_key.values())))


def _display_key(key: str) -> str:
    return "+".join(p.capitalize() if len(p) > 1 else p.upper() for p in key.split("+"))


def expand_ops(loaded: Loaded, aid: str, values: dict[str, str], *, platform: str, allow_commands: bool) -> list[dict[str, Any]]:
    """The concrete operations of one action. Raises ParamError/ValueError when it cannot be done safely."""
    integ = loaded.integration
    action = integ.actions[aid]
    ops: list[dict[str, Any]] = []
    for op in action.steps:
        k = op.kind()
        if k == "key":
            key = _key_for(op.key, platform)  # type: ignore[arg-type]
            if not assistant.key_allowed(key):
                raise ValueError(f"key '{key}' is not allowed")
            ops.append({"op": "key", "key": key})
        elif k == "type":
            text = _fill(op.type_ or "", values)
            if PLACEHOLDER.search(text):
                raise ParamError("a value is missing")
            ops.append({"op": "type", "text": text[: assistant.MAX_TYPE_CHARS]})
        elif k == "scroll":
            ops.append({"op": "scroll", "dir": op.scroll})
        elif k == "wait":
            ops.append({"op": "wait", "ms": op.wait})
        elif k == "wait_for_window":
            ops.append({"op": "wait_window", "contains": _fill(op.wait_for_window or "", values), "timeout": op.timeout})
        elif k == "exec":
            if not (loaded.trusted or allow_commands):
                raise PermissionError("this integration runs a program, which needs 'Let my own integrations run programs' in Settings")
            argv = [_fill(a, values) for a in op.exec or []]
            if any(PLACEHOLDER.search(a) for a in argv):
                raise ParamError("a value is missing")
            if any(a.startswith("-") and a != (op.exec or [])[i] for i, a in enumerate(argv)):
                raise ParamError("a value that starts with '-' cannot be passed to a program")
            ops.append({"op": "exec", "argv": argv})
        elif k == "launch":
            if integ.launch is None or not (loaded.trusted or allow_commands):
                raise PermissionError("starting this app needs 'Let my own integrations run programs' in Settings")
            ops.append({"op": "launch", "argv": list(integ.launch.command), "wait_for_window": integ.launch.wait_for_window, "timeout": integ.launch.timeout})
    return ops


def _tip(action: Action, ops: list[dict[str, Any]], values: dict[str, str]) -> str:
    if action.tip:
        return _fill(action.tip, values)
    keys = [o["key"] for o in ops if o["op"] == "key"]
    if len(keys) == 1 and len(ops) == 1:
        return f"Press {_display_key(keys[0])} ({action.title[:1].lower() + action.title[1:]})."
    return action.title


@dataclass
class Ctx:
    goal: str
    app: str = ""
    window: str = ""
    platform: str = "linux"
    control: str = "off"
    confirm_sensitive: bool = True
    allow_commands: bool = False
    enabled: bool = True
    disabled: frozenset[str] = frozenset()
    teach: bool = False  # the person wants to be shown, not have it done
    # MCP servers as Settings has them: name -> {"enabled": bool, "tools": {tool: read_only|None} | None (not started yet), "policy": {...}}
    mcp: dict[str, dict[str, Any]] = field(default_factory=dict)


def pick_mcp(a: Action, ctx: Ctx) -> tuple[Any, str, str] | None:
    """The first MCP call of this action that can be made now: (call, server name, "allow"|"ask")."""
    for call in a.mcp:
        for name in call.server:
            info = ctx.mcp.get(name)
            if not info or not info.get("enabled"):
                continue
            tools = info.get("tools")  # None: the server has not been started yet, so its tools are not known; it is started when called
            if tools is not None and call.tool not in tools:
                continue
            mode = mcp_policy.decide(info.get("policy"), call.tool, (tools or {}).get(call.tool))
            if mode == "deny":
                continue
            return call, name, mode
    return None


def _mcp_step(a: Action, aid: str, values: dict[str, str], ctx: Ctx, picked: tuple[Any, str, str]) -> dict[str, Any]:
    call, server, mode = picked
    args = {k: (_fill(v, values) if isinstance(v, str) else v) for k, v in call.args.items()}
    if any(isinstance(v, str) and PLACEHOLDER.search(v) for v in args.values()):
        raise ParamError("a value is missing")
    risky = bool(assistant._RISKY.search(" ".join(values.values()))) or bool(assistant._MONEY.search(" ".join(values.values())))
    title = _fill(a.title, values)
    return {
        "kind": "ops", "action": aid, "title": title, "say": _fill(a.say or a.title, values),
        "ops": [{"op": "mcp", "server": server, "tool": call.tool, "args": args, "report": a.report}],
        "expect": {}, "needs_focus": False,
        "confirm": ctx.control == "ask" or mode == "ask" or (ctx.confirm_sensitive and (a.sensitive or risky)),
        "tip": _fill(a.tip, values) if a.tip else title,
    }


def _step_for(loaded: Loaded, aid: str, values: dict[str, str], ctx: Ctx, overall: str) -> dict[str, Any]:
    integ = loaded.integration
    a = integ.actions[aid]
    picked = pick_mcp(a, ctx) if a.mcp else None
    if picked and (a.prefer_mcp or not a.steps):
        return _mcp_step(a, aid, values, ctx, picked)
    if not a.steps:
        wanted = ", ".join(sorted({n for c in a.mcp for n in c.server}))
        raise PermissionError(f"this needs an MCP server ({wanted}) that is set up and switched on in Settings")
    ops = expand_ops(loaded, aid, values, platform=ctx.platform, allow_commands=ctx.allow_commands)
    typed = any(o["op"] == "type" for o in ops)
    if typed and (assistant._SECRET.search(ctx.window or "") or assistant._SECRET.search(overall)):
        raise PermissionError("that looks like a password or secret field")
    risky_key = any(o["op"] == "key" and o["key"] in assistant._RISKY_KEYS for o in ops)
    risky_text = bool(assistant._RISKY.search(" ".join(values.values()))) or bool(assistant._MONEY.search(" ".join(values.values())))
    confirm = ctx.control == "ask" or (ctx.confirm_sensitive and (a.sensitive or risky_key or risky_text))
    title = _fill(a.title, values)
    return {
        "kind": "ops",
        "action": aid,
        "title": title,
        "say": _fill(a.say or a.title, values),
        "ops": ops,
        "expect": a.expect.model_dump(exclude_defaults=True),
        "needs_focus": a.needs_focus,
        "confirm": confirm,
        "tip": _tip(a, ops, values),
    }


def _look(text: str, overall: str) -> dict[str, Any]:
    goal = text if text.strip() == overall.strip() else f"{text} (part of the task: {overall.strip()[:300]})"
    return {"kind": "look", "goal": goal[:900], "title": text[:120]}


# --------------------------------------------------------------------------------------------- the planning model
_PLAN_SYSTEM = """You turn a request into a short list of steps for the app {name}. Reply with ONLY JSON:
{{"steps": [{{"action": "<action id>", "params": {{"<name>": "<value>"}}}} or {{"look": "<what to find or click on the screen>"}} , ...]}}

Actions you can use (id - what it does; values it needs in brackets):
{catalog}

Rules:
- Use an action whenever one fits. It is faster and exact. Keep the order the person gave.
- Use {{"look": "..."}} only for something that must be found on the screen: a button or box on a web page, a result in a list, an image. Describe that one thing as a short instruction.
- Copy values from the request. Never invent a value; if one is missing use look.
- For a well-known website's own search (YouTube, Google, Wikipedia, GitHub, Amazon), you may use an address action with that site's search address when you are sure of it, for example https://www.youtube.com/results?search_query=baby+shark . Otherwise use look.
- At most {limit} steps. No commentary."""


def _catalog(integ: Integration) -> str:
    lines = []
    for aid, a in integ.actions.items():
        ps = ", ".join(f"{n}: {p.description or p.type}" for n, p in a.params.items())
        lines.append(f"- {aid}{f' [{ps}]' if ps else ''} - {a.description or a.title}")
    return "\n".join(lines)


async def _ask_model(integ: Integration, goal: str, provider: Any) -> list[dict[str, Any]]:
    resp = await provider.complete_json(
        capability="screen_plan",
        system_prompt=_PLAN_SYSTEM.format(name=integ.name, catalog=_catalog(integ), limit=MAX_PLAN_STEPS),
        user_payload={"request": goal[:600]},
        json_schema={"type": "object"},
        timeout=12.0,
    )
    steps = resp.content.get("steps") if isinstance(resp.content, dict) else None
    if not isinstance(steps, list):
        raise ValueError("no steps")
    return [s for s in steps if isinstance(s, dict)][:MAX_PLAN_STEPS]


_GENERIC = frozenset("the and for with this that page from your into open use current find search show click select press type make take get set turn switch start go browse look".split())
_URLISH = re.compile(r"(?:https?://|about:)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|dev|app|co|edu|gov|tv|me|ai|info|uk|de|fr|in|pk)\b", re.I)


def relevant(integ: Integration, goal: str) -> bool:
    """Cheap test before spending a model call: does the request talk about things this integration can do?
    ("find the panda in the picture" is about the picture, not about Firefox's find bar.)"""
    vocab: set[str] = set()
    for a in integ.actions.values():
        vocab |= _tokens(a.title, a.description, " ".join(a.phrases))
    vocab = {w for w in vocab if w not in _GENERIC}
    if vocab & _tokens(goal) - _GENERIC:
        return True
    return bool(_URLISH.search(goal)) and any(p.type == "url" for a in integ.actions.values() for p in a.params.values())


ModelFactory = Callable[[], Any]


async def make_plan(ctx: Ctx, *, provider_factory: ModelFactory | None = None) -> dict[str, Any]:
    """-> {"integration": {...}|None, "steps": [...], "source": "phrases"|"model"|"mixed"|"none", "notes": [...]}. Empty steps = use the vision loop."""
    empty: dict[str, Any] = {"integration": None, "steps": [], "source": "none", "notes": []}
    if not ctx.enabled or not (ctx.goal or "").strip():
        return empty
    if assistant._TERMINALS.search(f"{ctx.app} {ctx.window}"):
        return empty
    loaded, in_front = pick(ctx.app, ctx.window, ctx.goal, disabled=set(ctx.disabled))
    if loaded is None:
        return empty
    integ = loaded.integration
    if ctx.platform not in integ.platforms:
        return {**empty, "notes": [f"{integ.name} has no shortcuts for {ctx.platform}."]}
    meta = {"id": integ.id, "name": integ.name, "trusted": loaded.trusted, "match": {"apps": integ.match.apps, "windows": integ.match.windows},
            "has_launch": integ.launch is not None}
    notes: list[str] = []
    overall = ctx.goal.strip()

    # 1. phrases ("open firefox and go to x" is "go to x" once Firefox is in front)
    names = "|".join(re.escape(n) for n in [integ.name.lower(), *integ.match.apps])
    spoken = re.sub(rf"^(?:open|launch|start|switch to)\s+(?:the\s+)?(?:{names})(?:\s+(?:and|then)\s+|[,;]\s*)", "", overall, flags=re.I)
    parts = split_sequence(spoken) or [spoken]
    matched = [match_phrase(integ, p) for p in parts]
    raw: list[dict[str, Any]]
    source = "phrases"
    if all(matched):
        raw = [{"action": m[0], "params": m[1]} for m in matched if m]
    else:
        raw = []
        # 2. the planning model, when the request is about something this app can do
        if relevant(integ, overall) and provider_factory is not None:
            try:
                raw = await _ask_model(integ, overall, provider_factory())
                source = "model"
            except Exception as exc:  # no model, slow model, nonsense: fall back below
                log.info("integration planner unavailable: %s", exc)
                raw = []
        if not raw:
            source = "mixed"
            raw = [{"action": m[0], "params": m[1]} if m else {"look": p} for p, m in zip(parts, matched)]
            if not any("action" in r for r in raw):
                return {**empty, "integration": meta}  # nothing for the integration to do: look, with the app's notes

    steps: list[dict[str, Any]] = []
    for r in raw:
        aid = str(r.get("action") or "").strip()
        if aid and aid in integ.actions:
            a = integ.actions[aid]
            try:
                vals = {}
                given = r.get("params") if isinstance(r.get("params"), dict) else {}
                for n, p in a.params.items():
                    if n in given and str(given[n]).strip():
                        vals[n] = normalize_param(n, p, given[n])
                    elif p.default is not None:
                        vals[n] = normalize_param(n, p, p.default)
                    elif p.required:
                        raise ParamError(f"'{n}' is missing")
                steps.append(_step_for(loaded, aid, vals, ctx, overall))
                continue
            except (ParamError, PermissionError, ValueError) as exc:
                notes.append(f"{a.title}: {exc}. I'll look at the screen for that part.")
                steps.append(_look(a.title if not r.get("look") else str(r["look"]), overall))
                continue
        text = str(r.get("look") or r.get("goal") or "").strip()
        if text:
            steps.append(_look(text, overall))
    steps = steps[:MAX_PLAN_STEPS]
    if not any(s["kind"] == "ops" for s in steps):
        return {**empty, "integration": meta, "notes": notes}

    # the app must be in front before keys go to it
    if any(s["kind"] == "ops" and s["needs_focus"] for s in steps) and not in_front:
        try:
            launch = _launch_step(loaded, ctx)
        except (PermissionError, ValueError) as exc:
            return {**empty, "integration": meta, "notes": notes + [f"{integ.name} is not in front and cannot be started here ({exc}). I'll look at the screen instead."]}
        if launch is None:
            return {**empty, "integration": meta, "notes": notes + [f"Switch to {integ.name} first, then ask again; I'll look at the screen meanwhile."]}
        steps.insert(0, launch)

    # only showing: say what to press instead of pressing it
    if ctx.control not in ("ask", "auto") or ctx.teach:
        if any(s["kind"] == "look" for s in steps):
            return {**empty, "integration": meta, "notes": notes}
        steps = [{"kind": "tell", "say": s["tip"], "title": s["title"]} for s in steps if s["kind"] == "ops" and s["action"] != "launch"]
        return {"integration": meta, "steps": steps, "source": source, "notes": notes, "mode": "show"}
    return {"integration": meta, "steps": steps, "source": source, "notes": notes, "mode": "do"}


def _launch_step(loaded: Loaded, ctx: Ctx) -> dict[str, Any] | None:
    integ = loaded.integration
    if integ.launch is None:
        return None
    if not (loaded.trusted or ctx.allow_commands):
        raise PermissionError("starting it needs 'Let my own integrations run programs' in Settings")
    return {
        "kind": "ops", "action": "launch", "title": f"Open {integ.name}", "say": f"Opening {integ.name}.", "needs_focus": False,
        "ops": [{"op": "launch", "argv": list(integ.launch.command), "wait_for_window": integ.launch.wait_for_window, "timeout": integ.launch.timeout}],
        "expect": {}, "confirm": ctx.control == "ask", "tip": f"Open {integ.name}.",
    }


# --------------------------------------------------------------------------------------------- notes for the vision model
def hints_for(app: str, window: str, goal: str, *, disabled: set[str] | None = None, limit: int = 1400) -> str:
    """What a model that only sees a screenshot should know about this app (layout, where controls are)."""
    loaded, in_front = pick(app, window, "", disabled=disabled)
    if loaded is None or not in_front:
        return ""
    v = loaded.integration.vision
    if not v.notes and not v.tasks:
        return ""
    lines = [f"Notes about {loaded.integration.name} (from its integration):"]
    if v.notes:
        lines.append(" ".join(v.notes.split()))
    g = _tokens(goal)
    ranked = sorted(v.tasks, key=lambda t: -len(g & _tokens(t.when, t.hint)))
    for t in ranked[:6]:
        if g & _tokens(t.when, t.hint) or len(v.tasks) <= 3:
            lines.append(f"- {t.when}: {t.hint}")
    text = "\n".join(lines)
    return text[:limit]


def summary(loaded: Loaded) -> dict[str, Any]:
    i = loaded.integration
    return {
        "id": i.id, "name": i.name, "description": i.description, "version": str(i.version), "author": i.author,
        "source": loaded.source, "path": loaded.path, "trusted": loaded.trusted, "overrides_builtin": loaded.overrides_builtin,
        "apps": i.match.apps, "platforms": i.platforms, "has_launch": i.launch is not None,
        "actions": [{"id": aid, "title": a.title, "params": list(a.params), "runs_program": any(o.kind() in ("exec", "launch") for o in a.steps),
                     "mcp_servers": sorted({n for c in a.mcp for n in c.server})} for aid, a in i.actions.items()],
        "runs_programs": i.launch is not None or any(o.kind() in ("exec", "launch") for a in i.actions.values() for o in a.steps),
        "vision_notes": bool(i.vision.notes or i.vision.tasks),
    }

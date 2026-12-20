"""What the switched-on MCP servers can do, found before a task is planned, and calling them under the user's rules.

The assistant must check its tools before acting: every turn it is told which servers are on (one line each), and it can
search their tools by meaning (`find_tools`). Tool lists come from the running server, else from the list remembered the last
time the server ran; a server that was switched on but never started is started once (that is what switching it on allowed).
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.mcp import policy as policy_mod
from app.mcp import store
from app.mcp.manager import McpError, manager
from app.mcp.spec import ServerSpec

START_TIMEOUT = 25.0
_WORD = re.compile(r"[a-z0-9]+")
_STOP = {"the", "a", "an", "to", "of", "in", "on", "and", "or", "for", "my", "me", "it", "is", "with", "this", "that", "please", "can", "you", "i"}


@dataclass
class McpTool:
    server: str
    name: str
    description: str
    schema: dict[str, Any]
    read_only: bool | None
    mode: str  # allow | ask | deny

    def line(self) -> str:
        props = (self.schema or {}).get("properties") or {}
        req = set((self.schema or {}).get("required") or [])
        args = ", ".join(f"{k}{'' if k in req else '?'}" for k in list(props)[:8])
        flag = "" if self.mode == "allow" else " [asks the user first]" if self.mode == "ask" else " [blocked]"
        return f"{self.server}/{self.name}({args}): {self.description.strip().splitlines()[0][:160] if self.description else ''}{flag}"


def enabled_servers(db: Session) -> dict[str, ServerSpec]:
    return {n: s for n, s in store.load(db)["servers"].items() if s.enabled}


def server_lines(db: Session) -> list[str]:
    """One line per switched-on server, for the assistant's standing context."""
    out = []
    cache = store.load_tool_cache(db)
    for n, s in enabled_servers(db).items():
        tools = manager.cached_tools(n)
        count = len(tools) if tools is not None else len(cache.get(n) or [])
        out.append(f"{n}: {(s.description or s.title or '').strip()[:140]}" + (f" ({count} tools)" if count else ""))
    return out


async def catalog(db: Session, *, start_missing: bool = True) -> list[McpTool]:
    data = store.load(db)
    cache = store.load_tool_cache(db)
    out: list[McpTool] = []
    for name, spec in data["servers"].items():
        if not spec.enabled:
            continue
        pol = data["policy"].get(name) or policy_mod.clean(None)
        live = manager.cached_tools(name)
        tools: list[dict[str, Any]] | None = [t.public() for t in live] if live is not None else cache.get(name)
        if tools is None and start_missing:
            try:
                started = await asyncio.wait_for(manager.list_tools(spec), START_TIMEOUT)
                tools = [t.public() for t in started]
                store.save_tool_cache(db, name, tools)
            except (McpError, asyncio.TimeoutError):
                tools = None
        for t in tools or []:
            mode = policy_mod.decide(pol, t["name"], t.get("read_only"))
            out.append(McpTool(name, t["name"], t.get("description") or "", t.get("schema") or {}, t.get("read_only"), mode))
    return out


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


def rank(tools: list[McpTool], query: str, limit: int = 12) -> list[McpTool]:
    """Tools most likely to help with `query`: word overlap with the tool's name, description and server, plus a bonus
    when the task names the server's app (\"firefox\" -> firefox-devtools-mcp). Blocked tools are left out."""
    q = _words(query)
    scored: list[tuple[float, McpTool]] = []
    for t in tools:
        if t.mode == "deny":
            continue
        name_w = _words(t.name.replace("_", " ").replace("-", " "))
        desc_w = _words(t.description[:400])
        server_w = _words(t.server.replace("-", " "))
        s = 2.0 * len(q & name_w) + 1.0 * len(q & desc_w) + 1.5 * len(q & server_w)
        if s > 0:
            scored.append((s, t))
    scored.sort(key=lambda x: -x[0])
    return [t for _s, t in scored[:limit]]


async def call(db: Session, server: str, tool: str, args: dict[str, Any], *, confirmed: bool = False) -> dict[str, Any]:
    """-> {"status": "ok"|"error"|"needs_confirmation"|"denied"|"off", "text": ...}. The same rules as /api/v1/mcp/call."""
    from app.permissions.service import record_audit

    data = store.load(db)
    spec = data["servers"].get(server)
    if spec is None or not spec.enabled:
        return {"status": "off", "text": f"There is no switched-on tool server called '{server}'."}
    try:
        tools = await manager.list_tools(spec)
    except McpError as exc:
        return {"status": "error", "text": str(exc)}
    store.save_tool_cache(db, server, [t.public() for t in tools])
    info = next((t for t in tools if t.name == tool), None)
    if info is None:
        names = ", ".join(t.name for t in tools[:30])
        return {"status": "error", "text": f"'{server}' has no tool '{tool}'. It has: {names}"}
    mode = policy_mod.decide(data["policy"].get(server) or policy_mod.clean(None), info.name, info.read_only)
    if mode == "deny":
        record_audit(db, "mcp.call", actor="assistant", target=f"{server}/{tool}", allowed=False, details={"reason": "denied"})
        return {"status": "denied", "text": f"'{tool}' is blocked in Settings."}
    if mode == "ask" and not confirmed:
        return {"status": "needs_confirmation", "text": f"{info.title} ({server}) needs the user's OK first."}
    try:
        text, is_error = await manager.call(spec, tool, args)
    except McpError as exc:
        return {"status": "error", "text": str(exc)}
    record_audit(db, "mcp.call", actor="assistant", target=f"{server}/{tool}", allowed=True,
                 details={"arguments": sorted(args), "error": is_error, "asked": mode == "ask"})
    return {"status": "error" if is_error else "ok", "text": text}

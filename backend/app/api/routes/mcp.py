"""MCP servers: import them from Claude Desktop / Claude Code / Cursor / VS Code, install .mcpb extensions, say which tools may run,
and call them. See docs/MCP.md."""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.infrastructure.db import get_db
from app.mcp import bundle as bundle_mod, policy as policy_mod, registry as registry_mod, spec as spec_mod, store
from app.mcp.manager import McpError, manager
from app.mcp.spec import ServerSpec
from app.permissions.service import record_audit

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp"])

MAX_BUNDLE_BYTES = 300 * 1024 * 1024
MAX_CONFIG_BYTES = 2 * 1024 * 1024


# ------------------------------------------------------------------------------------------------ models
class ImportIn(BaseModel):
    text: str | None = Field(default=None, max_length=MAX_CONFIG_BYTES, description="The JSON of a config file (claude_desktop_config.json, .mcp.json, mcp.json …)")
    source: str | None = Field(default=None, description="Or the id of a known config file on this machine (see GET /discover)")
    names: list[str] | None = Field(default=None, description="Only these servers (default: all)")
    replace: bool = Field(default=False, description="Replace servers that already have this name")


class ServerIn(BaseModel):
    name: str = Field(max_length=40)
    transport: str = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str = ""
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    title: str = ""
    description: str = ""


class ServerPatch(BaseModel):
    enabled: bool | None = None
    title: str | None = None
    command: str | None = None
    args: list[str] | None = None
    url: str | None = None
    cwd: str | None = None
    env: dict[str, str | None] | None = Field(default=None, description="Set values; null removes one; names not listed stay as they are")
    headers: dict[str, str | None] | None = None
    policy: dict[str, Any] | None = Field(default=None, description='{"default": "auto|ask|allow|deny", "tools": {"tool": "allow|ask|deny"}}')


class CallIn(BaseModel):
    server: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    confirmed: bool = Field(default=False, description="The user approved this call (needed when the tool asks first)")
    timeout: float = Field(default=60, ge=1, le=300)


class BundleInstallIn(BaseModel):
    path: str = Field(description="Path of a .mcpb / .dxt file on the machine that runs the server")
    config: dict[str, Any] = Field(default_factory=dict, description="Values for the bundle's settings (user_config)")


class BundleConfigIn(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------------------------------------ helpers
def _runtimes() -> dict[str, bool]:
    import shutil

    return {n: bool(shutil.which(n)) for n in ("node", "npx", "uvx", "docker", "python3")}


def _view(s: ServerSpec, pol: dict[str, Any]) -> dict[str, Any]:
    tools = manager.cached_tools(s.name)
    p = pol.get(s.name) or policy_mod.clean(None)
    return {
        **spec_mod.masked(s), "policy": p, "running": s.name in manager.running(), "health": _health(s),
        "tools": [{**t.public(), "decision": policy_mod.decide(p, t.name, t.read_only)} for t in tools] if tools is not None else None,
    }


def _health(s: ServerSpec) -> dict[str, Any]:
    """linked: started and listed its tools; failed: could not start or answer (with why); unknown: not checked since the
    server (Pacteus) started; off: switched off."""
    st = dict(manager.status.get(s.name) or {})
    if not s.enabled:
        return {"state": "off", **{k: st[k] for k in ("last_used",) if k in st}}
    if s.name in manager.running():
        st["state"] = "linked"
        st["tools"] = len(manager.cached_tools(s.name) or [])
    return {"state": st.pop("state", "unknown"), **st}


def _lookup(db: Session, name: str) -> tuple[dict[str, ServerSpec], dict[str, Any], ServerSpec]:
    data = store.load(db)
    spec = data["servers"].get(name)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"There is no MCP server called '{name}'")
    return data["servers"], data["policy"], spec


def _commit(db: Session, servers: dict[str, ServerSpec], pol: dict[str, Any]) -> None:
    store.save(db, servers, pol)
    db.commit()


def _config_text(body: ImportIn) -> str:
    if body.text:
        return body.text
    if body.source:
        for sid, _label, path in store.known_config_files():
            if sid == body.source:
                try:
                    if path.stat().st_size > MAX_CONFIG_BYTES:
                        raise HTTPException(status_code=413, detail=f"{path} is unreasonably large")
                    return path.read_text(encoding="utf-8")
                except OSError as exc:
                    raise HTTPException(status_code=404, detail=f"Cannot read {path}: {exc.strerror or exc}") from None
        raise HTTPException(status_code=400, detail=f"Unknown source '{body.source}'")
    raise HTTPException(status_code=400, detail="Send the config text, or the id of a known config file")


# ------------------------------------------------------------------------------------------------ list, discover
@router.get("")
def list_servers(db: Session = Depends(get_db)) -> dict[str, Any]:
    data = store.load(db)
    return {"servers": [_view(s, data["policy"]) for s in data["servers"].values()], "runtimes": _runtimes(), "bundles_dir": str(store.bundles_dir())}


@router.post("/health")
async def check_health(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Start every switched-on server (if it is not running) and ask for its tools: is it really linked? In parallel,
    at most 45 s each. Nothing is called."""
    data = store.load(db)
    enabled = [s for s in data["servers"].values() if s.enabled]

    async def one(spec: ServerSpec) -> None:
        try:
            tools = await asyncio.wait_for(manager.list_tools(spec), 45)
            store.save_tool_cache(db, spec.name, [t.public() for t in tools])
        except asyncio.TimeoutError:
            manager.status.setdefault(spec.name, {}).update(state="failed", error="It did not answer within 45 seconds.")
        except McpError:
            pass  # list_tools recorded why

    await asyncio.gather(*(one(s) for s in enabled))
    db.commit()
    return {"servers": {s.name: _health(s) for s in data["servers"].values()}}


@router.get("/discover")
def discover() -> dict[str, Any]:
    """Config files of other assistants that exist on this machine, with how many servers each holds. Nothing is imported."""
    found = []
    for sid, label, path in store.known_config_files():
        try:
            if not path.is_file() or path.stat().st_size > MAX_CONFIG_BYTES:
                continue
            parsed = spec_mod.parse_config_text(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if parsed["servers"] or parsed["problems"]:
            found.append({"id": sid, "label": label, "path": str(path), "servers": [s.name for s in parsed["servers"]], "problems": parsed["problems"]})
    return {"found": found}


# ------------------------------------------------------------------------------------------------ import
@router.post("/import/preview")
def import_preview(body: ImportIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    parsed = spec_mod.parse_config_text(_config_text(body))
    have = set(store.load(db)["servers"])
    return {
        "where": parsed["where"], "problems": parsed["problems"], "notes": parsed["notes"],
        "servers": [{**spec_mod.masked(s), "exists": s.name in have} for s in parsed["servers"]],
    }


@router.post("/import")
def import_servers(body: ImportIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    parsed = spec_mod.parse_config_text(_config_text(body))
    data = store.load(db)
    servers, pol = data["servers"], data["policy"]
    added, skipped = [], []
    for s in parsed["servers"]:
        if body.names is not None and s.name not in body.names:
            continue
        if s.name in servers and not body.replace:
            skipped.append(s.name)
            continue
        if s.name in servers:
            asyncio_close(s.name)
        servers[s.name] = s  # never enabled by an import
        pol.setdefault(s.name, policy_mod.clean(None))
        added.append(s.name)
    if added:
        _commit(db, servers, pol)
        record_audit(db, "mcp.imported", actor="user", target="mcp", allowed=True, details={"servers": added})
        db.commit()
    return {"added": added, "already_there": skipped, "problems": parsed["problems"], "notes": parsed["notes"]}


def asyncio_close(name: str) -> None:
    import asyncio

    try:
        asyncio.get_running_loop().create_task(manager.close(name))
    except RuntimeError:
        pass


# ------------------------------------------------------------------------------------------------ add, change, remove
@router.post("/servers")
def add_server(body: ServerIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    if body.transport not in ("stdio", "http", "sse"):
        raise HTTPException(status_code=400, detail="transport must be stdio, http or sse")
    s = ServerSpec(**{**body.model_dump(), "name": spec_mod.clean_name(body.name), "source": "manual"})
    bad = s.problems()
    if bad:
        raise HTTPException(status_code=400, detail="; ".join(bad))
    data = store.load(db)
    if s.name in data["servers"]:
        raise HTTPException(status_code=409, detail=f"There is already a server called '{s.name}'")
    data["servers"][s.name] = s
    data["policy"][s.name] = policy_mod.clean(None)
    _commit(db, data["servers"], data["policy"])
    record_audit(db, "mcp.added", actor="user", target=s.name, allowed=True, details={"transport": s.transport})
    db.commit()
    return _view(s, data["policy"])


@router.put("/servers/{name}")
async def update_server(name: str, body: ServerPatch, db: Session = Depends(get_db)) -> dict[str, Any]:
    servers, pol, s = _lookup(db, name)
    d = s.model_dump()
    for f in ("title", "command", "args", "url", "cwd"):
        v = getattr(body, f)
        if v is not None:
            d[f] = v
    for f in ("env", "headers"):
        patch = getattr(body, f)
        if patch is not None:
            cur = dict(d[f])
            for k, v in patch.items():
                if v is None:
                    cur.pop(k, None)
                else:
                    cur[k] = v
            d[f] = cur
    if body.enabled is not None:
        d["enabled"] = body.enabled
    new = ServerSpec(**d)
    bad = new.problems()
    if bad:
        raise HTTPException(status_code=400, detail="; ".join(bad))
    if new.enabled and spec_mod.needs_user_input(new):
        raise HTTPException(status_code=400, detail="Fill in " + ", ".join(spec_mod.needs_user_input(new)) + " first: it was copied from another editor that supplies it")
    servers[name] = new
    if body.policy is not None:
        pol[name] = policy_mod.clean(body.policy)
    await manager.close(name)  # a changed or disabled server restarts or stops now
    _commit(db, servers, pol)
    if body.enabled is not None and body.enabled != s.enabled:
        record_audit(db, "mcp.enabled" if body.enabled else "mcp.disabled", actor="user", target=name, allowed=True,
                     details={"command": new.command, "args": len(new.args), "url": new.url})
        db.commit()
    return _view(new, pol)


@router.delete("/servers/{name}")
async def delete_server(name: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    servers, pol, s = _lookup(db, name)
    await manager.close(name)
    servers.pop(name)
    store.save_tool_cache(db, name, None)
    if s.bundle:
        bundle_mod.remove(store.bundles_dir(), s.bundle)
    _commit(db, servers, pol)
    record_audit(db, "mcp.removed", actor="user", target=name, allowed=True)
    db.commit()
    return {"removed": name}


# ------------------------------------------------------------------------------------------------ tools
@router.post("/servers/{name}/test")
async def test_server(name: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Start the server and list what it offers. Only for a server the user switched on."""
    _servers, pol, s = _lookup(db, name)
    if not s.enabled:
        raise HTTPException(status_code=409, detail=f"'{name}' is switched off. Switch it on first: that is you agreeing to run it.")
    try:
        tools = await manager.list_tools(s)
    except McpError as exc:
        return {"ok": False, "error": str(exc), "tools": []}
    store.save_tool_cache(db, name, [t.public() for t in tools])
    db.commit()
    p = pol.get(name) or policy_mod.clean(None)
    return {"ok": True, "error": "", "tools": [{**t.public(), "decision": policy_mod.decide(p, t.name, t.read_only)} for t in tools]}


@router.post("/call")
async def call_tool(body: CallIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Call one tool. The rules are applied here, whoever asks (the desktop assistant, the Settings page): off servers do not run,
    denied tools do not run, and a tool that asks first needs `confirmed: true`, which the caller may only send after the user said yes."""
    _servers, pol, s = _lookup(db, body.server)
    if not s.enabled:
        raise HTTPException(status_code=403, detail=f"'{body.server}' is switched off in Settings")
    try:
        tools = await manager.list_tools(s)
    except McpError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    info = next((t for t in tools if t.name == body.tool), None)
    if info is None:
        raise HTTPException(status_code=404, detail=f"'{body.server}' has no tool '{body.tool}'")
    p = pol.get(body.server) or policy_mod.clean(None)
    mode = policy_mod.decide(p, info.name, info.read_only)
    if mode == "deny":
        record_audit(db, "mcp.call", actor="assistant", target=f"{body.server}/{body.tool}", allowed=False, details={"reason": "denied"})
        db.commit()
        raise HTTPException(status_code=403, detail=f"'{body.tool}' is blocked in Settings")
    if mode == "ask" and not body.confirmed:
        raise HTTPException(status_code=409, detail={"needs_confirmation": True, "message": f"{info.title} ({body.server}) wants your OK first"})
    try:
        text, is_error = await manager.call(s, body.tool, body.args, body.timeout)
    except McpError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    # what was asked is recorded; values of the arguments are not (they can hold secrets or private text)
    record_audit(db, "mcp.call", actor="assistant", target=f"{body.server}/{info.name}", allowed=True,
                 details={"arguments": sorted(body.args), "error": is_error, "asked": mode == "ask"})
    db.commit()
    return {"ok": not is_error, "text": text, "is_error": is_error}


# ------------------------------------------------------------------------------------------------ bundles
async def _spool(request: Request) -> Path:
    size = int(request.headers.get("content-length") or 0)
    if size > MAX_BUNDLE_BYTES:
        raise HTTPException(status_code=413, detail="The bundle is larger than 300 MB")
    f = tempfile.NamedTemporaryFile(prefix="pacteus-mcpb-", suffix=".mcpb", delete=False)
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BUNDLE_BYTES:
                raise HTTPException(status_code=413, detail="The bundle is larger than 300 MB")
            f.write(chunk)
    finally:
        f.close()
    return Path(f.name)


def _bundle_path(raw: str) -> Path:
    p = Path(raw).expanduser()
    if p.suffix.lower() not in (".mcpb", ".dxt"):
        raise HTTPException(status_code=400, detail="That is not a .mcpb (or .dxt) file")
    if not p.is_file():
        raise HTTPException(status_code=404, detail=f"No such file on the machine that runs Pacteus: {p}")
    return p


def _inspect(path: Path) -> dict[str, Any]:
    try:
        return bundle_mod.inspect(path)
    except bundle_mod.BundleError as exc:
        raise HTTPException(status_code=400, detail="; ".join(exc.problems)) from None


def _install(db: Session, path: Path, config: dict[str, Any]) -> dict[str, Any]:
    try:
        spec, warns = bundle_mod.install(path, store.bundles_dir(), config)
    except bundle_mod.BundleError as exc:
        raise HTTPException(status_code=400, detail="; ".join(exc.problems)) from None
    data = store.load(db)
    old = data["servers"].get(spec.name)
    if old is not None:
        asyncio_close(spec.name)
        spec = spec.model_copy(update={"enabled": False})
    data["servers"][spec.name] = spec
    data["policy"].setdefault(spec.name, policy_mod.clean(None))
    _commit(db, data["servers"], data["policy"])
    record_audit(db, "mcp.bundle_installed", actor="user", target=spec.name, allowed=True, details={"replaced": old is not None})
    db.commit()
    return {"server": _view(spec, data["policy"]), "warnings": warns}


@router.post("/bundles/inspect")
def inspect_bundle_path(body: BundleInstallIn) -> dict[str, Any]:
    return _inspect(_bundle_path(body.path))


@router.post("/bundles/install")
def install_bundle_path(body: BundleInstallIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    return _install(db, _bundle_path(body.path), body.config)


@router.post("/bundles/upload/inspect")
async def inspect_bundle_upload(request: Request) -> dict[str, Any]:
    path = await _spool(request)
    try:
        return _inspect(path)
    finally:
        path.unlink(missing_ok=True)


@router.post("/bundles/upload/install")
async def install_bundle_upload(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The bundle is the request body; its settings are in the `X-Bundle-Config` header as JSON."""
    try:
        config = json.loads(request.headers.get("x-bundle-config") or "{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="X-Bundle-Config is not valid JSON") from None
    path = await _spool(request)
    try:
        return _install(db, path, config if isinstance(config, dict) else {})
    finally:
        path.unlink(missing_ok=True)


# ------------------------------------------------------------------------------------------------ registry
@router.get("/registry")
async def search_registry(q: str = "", limit: int = 20) -> dict[str, Any]:
    try:
        return {"results": await registry_mod.search(q, limit)}
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Could not reach the MCP registry: {exc}") from None

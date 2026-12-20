"""Where MCP servers are kept: llm_config.config["mcp"] (next to the vendor keys, with the same rule: values are write-only)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers import config_service
from app.config import settings
from app.infrastructure.models import LLMConfig
from app.mcp import policy as policy_mod
from app.mcp.spec import ServerSpec


def bundles_dir() -> Path:
    raw = getattr(settings, "mcp_dir", None) or os.environ.get("PACTEUS_MCP_DIR")
    if raw:
        return Path(raw).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "pacteus" / "mcp-bundles"


def load(db: Session) -> dict[str, Any]:
    raw = config_service.load_stored(db).get("mcp") or {}
    servers: dict[str, ServerSpec] = {}
    for name, d in (raw.get("servers") or {}).items():
        try:
            servers[name] = ServerSpec(**{**d, "name": name})
        except Exception:  # noqa: BLE001 - a hand-edited or older entry must not break the whole list
            continue
    return {"servers": servers, "policy": {n: policy_mod.clean(p) for n, p in (raw.get("policy") or {}).items()}}


def save(db: Session, servers: dict[str, ServerSpec], policy: dict[str, Any]) -> None:
    stored = config_service.load_stored(db)
    stored["mcp"] = {"servers": {n: s.model_dump() for n, s in servers.items()}, "policy": {n: p for n, p in policy.items() if n in servers}}
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()


def known_config_files() -> list[tuple[str, str, Path]]:
    """Where other assistants keep their MCP servers on this machine: (id, label, path). Only these are ever read."""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    mac = home / "Library" / "Application Support"
    desktop = (mac / "Claude" if sys.platform == "darwin" else appdata / "Claude" if sys.platform.startswith("win") else xdg / "Claude") / "claude_desktop_config.json"
    code_user = (mac / "Code" / "User" if sys.platform == "darwin" else appdata / "Code" / "User" if sys.platform.startswith("win") else xdg / "Code" / "User") / "mcp.json"
    return [
        ("claude-desktop", "Claude Desktop", desktop),
        ("claude-code", "Claude Code (user settings)", home / ".claude.json"),
        ("cursor", "Cursor", home / ".cursor" / "mcp.json"),
        ("vscode", "VS Code", code_user),
        ("windsurf", "Windsurf", home / ".codeium" / "windsurf" / "mcp_config.json"),
    ]


# --- tool lists, remembered between restarts ----------------------------------------------------------------------
# The assistant must know what each switched-on server can do *before* it decides how to do a task, without starting
# every server for every request. Lists are refreshed each time a server is started.
def load_tool_cache(db: Session) -> dict[str, list[dict[str, Any]]]:
    raw = config_service.load_stored(db).get("mcp_tools") or {}
    return {k: v for k, v in raw.items() if isinstance(v, list)}


def save_tool_cache(db: Session, name: str, tools: list[dict[str, Any]] | None) -> None:
    stored = config_service.load_stored(db)
    cache = dict(stored.get("mcp_tools") or {})
    if tools is None:
        cache.pop(name, None)
    else:
        cache[name] = [{k: t.get(k) for k in ("name", "title", "description", "schema", "read_only", "destructive")} for t in tools][:200]
    stored["mcp_tools"] = cache
    row = db.get(LLMConfig, "default")
    if row is None:
        row = LLMConfig(id="default", config={})
        db.add(row)
    row.config = stored
    db.flush()

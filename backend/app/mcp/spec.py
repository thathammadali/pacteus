"""What Pacteus stores for one MCP server, and import of the config files other assistants use.

Formats understood (all of them are "a map of server name -> entry"):
  Claude Desktop / Claude Code / Cursor / Windsurf / Agent Plugins   {"mcpServers": {name: {command, args, env} | {url, headers}}}
  VS Code                                                            {"servers": {...}} (also under "mcp": {"servers": ...})
  a bare map                                                         {name: {...}}
  OpenCode                                                           {"mcp": {name: {type: local, command: [...], environment: {...}}}}
Nothing imported is switched on: a stdio server is a program that runs as you, so the user turns each one on."""
from __future__ import annotations

import json
import os
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_VAR = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}")
_UNRESOLVABLE = re.compile(r"\$\{(?:input|workspaceFolder|workspaceFolderBasename|userHome|cwd|file|fileDirname)[^}]*\}")
SECRET_WORDS = re.compile(r"key|token|secret|password|passwd|auth|bearer|credential|cookie", re.I)
MAX_SERVERS = 50


class ServerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    transport: Literal["stdio", "http", "sse"] = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str = ""
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = False
    source: str = "manual"  # manual | import | bundle | registry
    bundle: str = ""  # folder name of an installed .mcpb bundle
    title: str = ""
    description: str = ""
    secrets: list[str] = Field(default_factory=list, description="Values (not names) to hide wherever they appear, e.g. a bundle setting marked sensitive")

    def problems(self) -> list[str]:
        out = []
        if not NAME_RE.match(self.name):
            out.append("the name must be lower-case letters, digits, - or _ (up to 40 characters)")
        if self.transport == "stdio":
            if not self.command.strip():
                out.append("a local server needs a command")
        else:
            if not re.match(r"^https?://", self.url):
                out.append("a remote server needs a URL starting with http:// or https://")
        return out


def clean_name(raw: str) -> str:
    n = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-")
    return n[:40] or "server"


def resolve_env_refs(value: str, environ: dict[str, str] | None = None) -> str:
    """${VAR} / ${env:VAR} -> the value from the environment (empty when unset). Other ${...} are left as they are."""
    env = os.environ if environ is None else environ
    return _VAR.sub(lambda m: env.get(m.group(1), ""), value)


def needs_user_input(spec: ServerSpec) -> list[str]:
    """Placeholders in an imported entry that only the editor it came from could fill ("${input:api-key}")."""
    blobs = [spec.command, spec.cwd, spec.url, *spec.args, *spec.env.values(), *spec.headers.values()]
    return sorted({m.group(0) for b in blobs for m in _UNRESOLVABLE.finditer(b)})


def _entries(data: Any) -> tuple[dict[str, Any], str]:
    if not isinstance(data, dict):
        return {}, "the file is not a JSON object"
    for path in (("mcpServers",), ("servers",), ("mcp", "servers"), ("mcp", "mcpServers"), ("mcp",)):
        cur: Any = data
        for p in path:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if isinstance(cur, dict) and cur:
            # OpenCode keeps its own settings next to servers under "mcp"; only dict values that look like servers count
            explicit = path != ("mcp",)
            found = {k: v for k, v in cur.items() if isinstance(v, dict) and (explicit or any(x in v for x in ("command", "url", "serverUrl", "httpUrl")))}
            if found:
                return found, ".".join(path)
    if data and all(isinstance(v, dict) and any(x in v for x in ("command", "url", "serverUrl", "httpUrl")) for v in data.values()):
        return data, "(top level)"
    return {}, "no servers found (looked for mcpServers, servers, mcp.servers)"


def _strs(d: Any) -> dict[str, str]:
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}


def parse_entry(name: str, e: dict[str, Any]) -> tuple[ServerSpec | None, list[str]]:
    notes: list[str] = []
    if e.get("disabled") is True or e.get("enabled") is False:
        notes.append("was switched off in the original; it is off here too")
    kind = str(e.get("type") or e.get("transport") or "").lower().replace("_", "-")
    url = str(e.get("url") or e.get("httpUrl") or e.get("serverUrl") or "")
    cmd = e.get("command")
    args = e.get("args") or []
    if isinstance(cmd, list):  # OpenCode: command is the whole argv
        cmd, args = (str(cmd[0]) if cmd else ""), [str(a) for a in cmd[1:]]
    env = _strs(e.get("env") or e.get("environment"))
    if url and not cmd:
        transport = "sse" if kind == "sse" else "http"
        spec = ServerSpec(name=clean_name(name), transport=transport, url=url, headers=_strs(e.get("headers")), source="import")
        if kind not in ("", "http", "streamable-http", "streamablehttp", "sse", "remote"):
            notes.append(f"transport '{kind}' read as {transport}")
    elif isinstance(cmd, str) and cmd:
        spec = ServerSpec(name=clean_name(name), transport="stdio", command=cmd, args=[str(a) for a in args] if isinstance(args, list) else [],
                          env=env, cwd=str(e.get("cwd") or ""), source="import")
    else:
        return None, [f"'{name}': no command and no url"]
    if spec.name != name:
        notes.append(f"renamed '{name}' to '{spec.name}'")
    missing = needs_user_input(spec)
    if missing:
        notes.append("uses " + ", ".join(missing) + ", which only the editor it came from can fill in; edit it before turning it on")
    return spec, notes


def parse_config_text(text: str) -> dict[str, Any]:
    """-> {"servers": [ServerSpec...], "notes": {name: [..]}, "problems": [..], "where": "mcpServers"}"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return {"servers": [], "notes": {}, "problems": [f"not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"], "where": ""}
    entries, where = _entries(data)
    out: dict[str, Any] = {"servers": [], "notes": {}, "problems": [], "where": where}
    if not entries:
        out["problems"].append(where)
        return out
    seen: set[str] = set()
    for name, e in list(entries.items())[:MAX_SERVERS]:
        spec, notes = parse_entry(str(name), e)
        if spec is None:
            out["problems"].extend(notes)
            continue
        if spec.name in seen:
            out["problems"].append(f"'{name}' has the same name as another entry once cleaned up ('{spec.name}'); skipped")
            continue
        seen.add(spec.name)
        bad = spec.problems()
        if bad:
            out["problems"].extend(f"'{name}': {b}" for b in bad)
            continue
        out["servers"].append(spec)
        if notes:
            out["notes"][spec.name] = notes
    if len(entries) > MAX_SERVERS:
        out["problems"].append(f"only the first {MAX_SERVERS} servers were read")
    return out


def masked(spec: ServerSpec) -> dict[str, Any]:
    """The server as the UI may see it: names of env vars and headers, never their values."""
    d = spec.model_dump()
    hide = [x for x in spec.secrets if x]

    def redact(t: str) -> str:
        for h in hide:
            t = t.replace(h, "••••")
        return t

    d["args"] = [redact(a) for a in spec.args]
    d["command"], d["cwd"], d["url"] = redact(spec.command), redact(spec.cwd), redact(spec.url)
    d["secrets"] = len(hide)
    d["env"] = {k: bool(v) for k, v in spec.env.items()}  # name -> is set
    d["headers"] = {k: bool(v) for k, v in spec.headers.items()}
    d["secret_names"] = sorted(k for k in [*spec.env, *spec.headers] if SECRET_WORDS.search(k))
    d["needs_input"] = needs_user_input(spec)
    return d

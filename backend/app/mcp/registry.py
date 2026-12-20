"""Find servers in the official MCP Registry (registry.modelcontextprotocol.io, read-only, no sign-in) and turn an entry into
something the user can review and add. The registry only lists where a server comes from; adding one is always the user's choice."""
from __future__ import annotations

from typing import Any

import httpx

from app.mcp.spec import ServerSpec, clean_name

BASE = "https://registry.modelcontextprotocol.io"


async def search(query: str, limit: int = 20, client: httpx.AsyncClient | None = None) -> list[dict[str, Any]]:
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        r = await client.get(f"{BASE}/v0.1/servers", params={"search": query, "limit": max(1, min(limit, 50))})
        r.raise_for_status()
        data = r.json()
    finally:
        if own:
            await client.aclose()
    out: list[dict[str, Any]] = []
    for item in data.get("servers", []) if isinstance(data, dict) else []:
        s = item.get("server", item) if isinstance(item, dict) else {}
        meta = (item.get("_meta") or {}).get("io.modelcontextprotocol.registry/official", {}) if isinstance(item, dict) else {}
        if meta.get("status") not in (None, "active"):
            continue
        out.append(summarize(s))
    return out


def _arg_values(args: Any) -> list[str]:
    return [str(a["value"]) for a in args or [] if isinstance(a, dict) and a.get("value") is not None and a.get("type", "positional") == "positional"]


def candidates(s: dict[str, Any]) -> list[ServerSpec]:
    """Ways to run this server, best first. Remote ones need no install; npm and PyPI ones need node / uv."""
    out: list[ServerSpec] = []
    base = clean_name(str(s.get("name", "server")).split("/")[-1])
    desc = str(s.get("description", ""))[:300]
    for r in s.get("remotes") or []:
        t = str(r.get("type", ""))
        if r.get("url") and t in ("streamable-http", "http", "sse"):
            out.append(ServerSpec(name=base, transport="sse" if t == "sse" else "http", url=str(r["url"]), source="registry", description=desc))
    for p in s.get("packages") or []:
        if not isinstance(p, dict) or str((p.get("transport") or {}).get("type", "stdio")) != "stdio":
            continue
        ident, ver, kind = str(p.get("identifier", "")), str(p.get("version", "")), str(p.get("registryType", ""))
        env = {str(e.get("name")): "" for e in p.get("environmentVariables") or [] if isinstance(e, dict) and e.get("name")}
        extra = _arg_values(p.get("packageArguments"))
        if kind == "npm" and ident:
            out.append(ServerSpec(name=base, command="npx", args=["-y", f"{ident}@{ver}" if ver else ident, *extra], env=env, source="registry", description=desc))
        elif kind == "pypi" and ident:
            out.append(ServerSpec(name=base, command="uvx", args=[f"{ident}=={ver}" if ver else ident, *extra], env=env, source="registry", description=desc))
        elif kind == "oci" and ident:
            out.append(ServerSpec(name=base, command="docker", args=["run", "-i", "--rm", ident, *extra], env={}, source="registry", description=desc))
    return out


def summarize(s: dict[str, Any]) -> dict[str, Any]:
    cands = candidates(s)
    return {
        "name": s.get("name", ""), "title": s.get("title") or s.get("name", ""), "description": str(s.get("description", ""))[:400],
        "version": s.get("version", ""), "repository": (s.get("repository") or {}).get("url", ""),
        "options": [{"label": _label(c), "server": c.model_dump(exclude={"secrets"})} for c in cands],
    }


def _label(c: ServerSpec) -> str:
    if c.transport != "stdio":
        return f"Remote server ({c.url})"
    return {"npx": "Run with npx (needs Node.js)", "uvx": "Run with uvx (needs uv)", "docker": "Run with Docker"}.get(c.command, f"Run {c.command}")

"""Which MCP tools may run without asking.

Per server there is a default mode, and each tool can override it:
  auto   (default)  tools the server marks read-only run freely; every other tool asks first; a tool with no hints asks
  ask               every tool asks first
  allow             every tool runs freely (the user said they trust this server)
  deny              nothing runs
The hints are the server's own claim, so they only decide how much to ask: they are never what keeps a bad server in check
(a server is a program you chose to run). Nothing runs at all until the user switches the server on."""
from __future__ import annotations

from typing import Any, Literal

Mode = Literal["allow", "ask", "deny"]
SERVER_MODES = ("auto", "ask", "allow", "deny")
TOOL_MODES = ("allow", "ask", "deny")


def decide(policy: dict[str, Any] | None, tool: str, read_only: bool | None) -> Mode:
    p = policy or {}
    explicit = (p.get("tools") or {}).get(tool)
    if explicit in TOOL_MODES:
        return explicit  # type: ignore[return-value]
    default = p.get("default", "auto")
    if default in ("allow", "ask", "deny"):
        return default
    return "allow" if read_only is True else "ask"


def clean(policy: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"default": "auto", "tools": {}}
    if isinstance(policy, dict):
        if policy.get("default") in SERVER_MODES:
            out["default"] = policy["default"]
        for k, v in (policy.get("tools") or {}).items() if isinstance(policy.get("tools"), dict) else []:
            if isinstance(k, str) and v in TOOL_MODES:
                out["tools"][k[:120]] = v
    return out

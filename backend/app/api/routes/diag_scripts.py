"""Run the workstation health scripts (tools/doctor.sh, tools/diagnose.sh) from Settings → Diagnostics and return their text.

Only these two fixed scripts can run, with no arguments, one at a time, with a time limit. They are read-only checks (doctor) and
a redacted report collector (diagnose); they run on the machine the server runs on."""
from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/v1/diagnostics/scripts", tags=["diagnostics"])

SCRIPTS = {
    "doctor": {"file": "doctor.sh", "title": "Doctor", "about": "Checks the toolchain, services, database, voice and screen-assistant setup. Changes nothing."},
    "diagnose": {"file": "diagnose.sh", "title": "Diagnose", "about": "Collects a redacted report for debugging: service state, logs, model, voice and screen settings."},
}
TIMEOUT_S = 120
MAX_CHARS = 200_000
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_lock = asyncio.Lock()


def repo_root() -> Path:
    env = os.environ.get("PACTEUS_REPO_ROOT")
    return Path(env) if env else Path(__file__).resolve().parents[4]


def _script(name: str) -> Path:
    info = SCRIPTS.get(name)
    if not info:
        raise HTTPException(status_code=404, detail="Unknown script")
    path = repo_root() / "tools" / info["file"]
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"{info['file']} was not found next to the server ({path.parent}). It is part of the source checkout, so Docker-only installs do not have it.",
        )
    return path


async def _session_env() -> dict[str, str]:
    """A user service does not always see the desktop session (display, runtime dir). Borrow it from systemd's user manager."""
    env = dict(os.environ)
    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "--user", "show-environment", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 3)
        for line in out.decode(errors="replace").splitlines():
            k, _, v = line.partition("=")
            if k in {"DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "XDG_SESSION_TYPE"} and v and k not in env:
                env[k] = v
    except Exception:
        pass
    env.setdefault("TERM", "dumb")
    return env


@router.get("")
def list_scripts() -> list[dict[str, Any]]:
    root = repo_root() / "tools"
    return [{"id": k, "title": v["title"], "about": v["about"], "available": (root / v["file"]).is_file()} for k, v in SCRIPTS.items()]


@router.post("/{name}")
async def run_script(name: str) -> dict[str, Any]:
    path = _script(name)
    if _lock.locked():
        raise HTTPException(status_code=409, detail="Another check is still running. Wait for it to finish.")
    async with _lock:
        started = time.perf_counter()
        proc = await asyncio.create_subprocess_exec(
            "bash", str(path), cwd=str(path.parent.parent), env=await _session_env(),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        timed_out = False
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
        except asyncio.TimeoutError:
            timed_out = True
            proc.kill()
            out, _ = await proc.communicate()
        text = _ANSI.sub("", out.decode(errors="replace"))
        if name == "diagnose":
            report = path.parent.parent / "diagnose-report.txt"  # the script writes its findings there, not to stdout
            if report.is_file():
                text = f"{text.strip()}\n\n{report.read_text(errors='replace')}"
        if timed_out:
            text += f"\n\n[stopped after {TIMEOUT_S} s]"
        truncated = len(text) > MAX_CHARS
        return {
            "id": name, "title": SCRIPTS[name]["title"], "exit_code": proc.returncode, "ok": proc.returncode == 0 and not timed_out,
            "output": text[-MAX_CHARS:], "truncated": truncated, "took_ms": round((time.perf_counter() - started) * 1000),
        }

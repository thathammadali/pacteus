"""Cross-platform Wayland/X11 ActivityWatch window & AFK heartbeat daemon."""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_IGNORE_APPS = {
    "gnome-shell",
    "gjs",
    "mutter-x11-frames",
    "aw-tauri",
    "xdg-desktop-portal-gnome",
    "xdg-desktop-portal-gtk",
}

_ATSPI_PROBE_CODE = """
import json
import gi
gi.require_version("Atspi", "2.0")
from gi.repository import Atspi

Atspi.init()
desktop = Atspi.get_desktop(0)
ignore = {"gnome-shell", "gjs", "mutter-x11-frames", "aw-tauri", "xdg-desktop-portal-gnome", "xdg-desktop-portal-gtk"}
candidates = []
for i in range(desktop.get_child_count()):
    app = desktop.get_child_at_index(i)
    if not app:
        continue
    aname = (app.get_name() or "").strip()
    if not aname or aname.lower() in ignore:
        continue
    for j in range(app.get_child_count()):
        win = app.get_child_at_index(j)
        if not win:
            continue
        title = (win.get_name() or "").strip()
        if not title:
            continue
        st = win.get_state_set()
        is_active = st.contains(Atspi.StateType.ACTIVE)
        is_focused = st.contains(Atspi.StateType.FOCUSED)
        is_showing = st.contains(Atspi.StateType.SHOWING)
        is_visible = st.contains(Atspi.StateType.VISIBLE)
        if is_active or is_focused or is_showing or is_visible:
            non_overlay = 1 if aname.lower() not in {"pacteus", "pacteus-desktop", "personal-os", "personal-os-desktop"} else 0
            score = (
                4 if is_active else 0,
                3 if is_focused else 0,
                non_overlay,
                2 if is_showing else 0,
                1 if is_visible else 0,
            )
            candidates.append((score, aname, title))
candidates.sort(key=lambda item: item[0], reverse=True)
if candidates:
    _, app_name, win_title = candidates[0]
    print(json.dumps({"app": app_name, "title": win_title}))
"""


def _run_cmd(args: list[str], timeout: float = 2.0) -> str | None:
    if not shutil.which(args[0]) and not os.path.exists(args[0]):
        return None
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout.strip()
    except Exception:
        return None
    return None


def _parse_gdbus_json_tuple(stdout: str | None) -> dict[str, Any] | None:
    if not stdout:
        return None
    text = stdout.strip()
    try:
        val = ast.literal_eval(text)
        if isinstance(val, tuple) and val and isinstance(val[0], str):
            data = json.loads(val[0])
            return data if isinstance(data, dict) else None
    except Exception:
        pass
    match = re.search(r"(\{.*\})", text, flags=re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(1).replace("\\'", "'").replace('\\"', '"'))
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None


def _extract_app_title_dict(data: dict[str, Any] | None) -> tuple[str, str] | None:
    if not data:
        return None
    app = str(data.get("wm_class") or data.get("class") or data.get("app_id") or data.get("app") or "").strip()
    title = str(data.get("title") or data.get("name") or "").strip()
    if not app and not title:
        return None
    return (app or "unknown", title)


def _detect_gnome_dbus_window() -> tuple[str, str] | None:
    targets = [
        (
            "org.gnome.Shell",
            "/org/gnome/Shell/Extensions/PacteusWindowTracker",
            "org.gnome.Shell.Extensions.PacteusWindowTracker.GetFocusedWindow",
        ),
        (
            "org.gnome.Shell",
            "/org/gnome/Shell/Extensions/PersonalOSWindowTracker",
            "org.gnome.Shell.Extensions.PersonalOSWindowTracker.GetFocusedWindow",
        ),
        (
            "org.gnome.Shell",
            "/org/gnome/Shell/Extensions/FocusedWindow",
            "org.gnome.Shell.Extensions.FocusedWindow.Get",
        ),
    ]
    for dest, obj_path, method in targets:
        out = _run_cmd(["gdbus", "call", "--session", "--dest", dest, "--object-path", obj_path, "--method", method])
        parsed = _extract_app_title_dict(_parse_gdbus_json_tuple(out))
        if parsed and parsed[0].lower() not in _IGNORE_APPS:
            return parsed
    return None


def _detect_wlroots_or_kde_window() -> tuple[str, str] | None:
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        out = _run_cmd(["hyprctl", "activewindow", "-j"])
        if out:
            try:
                parsed = _extract_app_title_dict(json.loads(out))
                if parsed:
                    return parsed
            except Exception:
                pass

    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        out = _run_cmd(["swaymsg", "-t", "get_tree"])
        if out:
            try:
                tree = json.loads(out)
                stack = [tree]
                while stack:
                    node = stack.pop()
                    if node.get("focused"):
                        app = node.get("app_id") or (node.get("window_properties") or {}).get("class") or ""
                        title = node.get("name") or ""
                        if app or title:
                            return (str(app).strip() or "unknown", str(title).strip())
                    stack.extend(node.get("nodes") or [])
                    stack.extend(node.get("floating_nodes") or [])
            except Exception:
                pass

    if shutil.which("kdotool"):
        wid = _run_cmd(["kdotool", "getactivewindow"])
        if wid:
            cls = (_run_cmd(["kdotool", "getwindowclassname", wid]) or "").strip()
            title = (_run_cmd(["kdotool", "getwindowname", wid]) or "").strip()
            if cls or title:
                return (cls or "unknown", title)

    return None


def _detect_x11_window() -> tuple[str, str] | None:
    if not shutil.which("xprop"):
        return None
    root_out = _run_cmd(["xprop", "-root", "_NET_ACTIVE_WINDOW"])
    if not root_out:
        return None
    m = re.search(r"0x[0-9a-fA-F]+", root_out)
    if not m or m.group(0).lower() == "0x0":
        return None
    wid = m.group(0)
    info = _run_cmd(["xprop", "-id", wid, "WM_CLASS", "_NET_WM_NAME", "WM_NAME"])
    if not info:
        return None

    app = ""
    title = ""
    for line in info.splitlines():
        if line.startswith("WM_CLASS") and "=" in line:
            parts = re.findall(r'"([^"]*)"', line.split("=", 1)[1])
            if parts:
                app = parts[-1].strip()
        elif (line.startswith("_NET_WM_NAME") or (line.startswith("WM_NAME") and not title)) and "=" in line:
            parts = re.findall(r'"([^"]*)"', line.split("=", 1)[1])
            if parts:
                title = parts[0].strip()

    if not app and not title:
        return None
    return (app or "unknown", title)


def _detect_atspi_window() -> tuple[str, str] | None:
    python_bins = [sys.executable]
    if "/usr/bin/python3" not in python_bins and os.path.exists("/usr/bin/python3"):
        python_bins.append("/usr/bin/python3")

    for py_bin in python_bins:
        out = _run_cmd([py_bin, "-c", _ATSPI_PROBE_CODE], timeout=2.5)
        if not out:
            continue
        try:
            parsed = _extract_app_title_dict(json.loads(out))
            if parsed:
                return parsed
        except Exception:
            continue
    return None


def detect_active_window() -> tuple[str, str] | None:
    """Detect the currently active desktop application and window title across Wayland & X11."""
    for fn in (
        _detect_gnome_dbus_window,
        _detect_wlroots_or_kde_window,
        _detect_x11_window,
        _detect_atspi_window,
    ):
        res = fn()
        if res is not None:
            return res
    return None


def detect_idle_seconds() -> float | None:
    """Detect user idle time in seconds via Mutter IdleMonitor D-Bus or xprintidle."""
    out = _run_cmd(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Mutter.IdleMonitor",
            "--object-path",
            "/org/gnome/Mutter/IdleMonitor/Core",
            "--method",
            "org.gnome.Mutter.IdleMonitor.GetIdletime",
        ]
    )
    if out:
        m = re.search(r"(\d+)", out)
        if m:
            return int(m.group(1)) / 1000.0

    xp_out = _run_cmd(["xprintidle"])
    if xp_out:
        m = re.search(r"(\d+)", xp_out)
        if m:
            return int(m.group(1)) / 1000.0

    return 0.0


class ActivityWatchWatcher:
    """Cross-platform ActivityWatch window & AFK heartbeat client."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        hostname: str | None = None,
        pulsetime: float = 10.0,
        poll_seconds: float = 2.0,
        afk_threshold_seconds: float = 180.0,
        transport: httpx.AsyncBaseTransport | None = None,
        window_detector: Callable[[], tuple[str, str] | None] | None = None,
        idle_detector: Callable[[], float | None] | None = None,
    ) -> None:
        self.base_url = (base_url or settings.activitywatch_url).rstrip("/")
        self.hostname = hostname or socket.gethostname()
        self.window_bucket = f"aw-watcher-window_{self.hostname}"
        self.afk_bucket = f"aw-watcher-afk_{self.hostname}"
        self.pulsetime = pulsetime
        self.poll_seconds = poll_seconds
        self.afk_threshold_seconds = afk_threshold_seconds
        self._transport = transport
        self._window_detector = window_detector or detect_active_window
        self._idle_detector = idle_detector or detect_idle_seconds
        self._buckets_ensured = False

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=4.0, transport=self._transport)

    async def ensure_buckets(self, client: httpx.AsyncClient) -> None:
        specs = [
            (self.window_bucket, "currentwindow"),
            (self.afk_bucket, "afkstatus"),
        ]
        for bucket_id, bucket_type in specs:
            resp = await client.post(
                f"{self.base_url}/api/0/buckets/{bucket_id}",
                json={
                    "client": "pacteus-aw-watcher",
                    "type": bucket_type,
                    "hostname": self.hostname,
                },
            )
            if resp.status_code not in {200, 201, 304}:
                resp.raise_for_status()
        self._buckets_ensured = True

    async def _send_heartbeat(
        self,
        client: httpx.AsyncClient,
        bucket_id: str,
        payload: dict[str, Any],
    ) -> None:
        url = f"{self.base_url}/api/0/buckets/{bucket_id}/heartbeat"
        resp = await client.post(url, params={"pulsetime": self.pulsetime}, json=payload)
        if resp.status_code == 404:
            await self.ensure_buckets(client)
            resp = await client.post(url, params={"pulsetime": self.pulsetime}, json=payload)
        resp.raise_for_status()

    async def poll_once(self) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        idle_sec = self._idle_detector()
        is_afk = idle_sec is not None and idle_sec >= self.afk_threshold_seconds

        win_info: tuple[str, str] | None = None
        if not is_afk:
            win_info = self._window_detector()

        async with self._client() as client:
            if not self._buckets_ensured:
                await self.ensure_buckets(client)

            await self._send_heartbeat(
                client,
                self.afk_bucket,
                {
                    "timestamp": now_iso,
                    "duration": 0,
                    "data": {"status": "afk" if is_afk else "not-afk"},
                },
            )

            window_sent = False
            if not is_afk and win_info is not None:
                app, title = win_info
                await self._send_heartbeat(
                    client,
                    self.window_bucket,
                    {
                        "timestamp": now_iso,
                        "duration": 0,
                        "data": {"app": app, "title": title},
                    },
                )
                window_sent = True

        return {
            "afk_sent": True,
            "window_sent": window_sent,
            "is_afk": is_afk,
            "app": win_info[0] if win_info else None,
            "title": win_info[1] if win_info else None,
        }

    async def run_forever(self) -> None:
        logger.info("Starting Pacteus ActivityWatch watcher for %s -> %s", self.hostname, self.base_url)
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._buckets_ensured = False
                logger.warning("ActivityWatch watcher poll failed (will retry): %s", exc)
            await asyncio.sleep(self.poll_seconds)


async def _amain() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    watcher = ActivityWatchWatcher()
    await watcher.run_forever()


if __name__ == "__main__":
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        pass

"""Native OS notification delivery adapter (Linux notify-send / Windows toast)."""
from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass


@dataclass(frozen=True)
class NotificationResult:
    delivered: bool
    channel: str
    detail: str


def send_native_notification(
    title: str,
    body: str,
    *,
    urgency: str = "normal",
    dry_run: bool = False,
) -> NotificationResult:
    safe_title = title[:120]
    safe_body = body[:240]
    if dry_run:
        return NotificationResult(True, "dry_run", f"{safe_title}: {safe_body}")

    sys_name = platform.system().lower()
    if sys_name == "linux":
        binary = shutil.which("notify-send")
        if not binary:
            return NotificationResult(False, "linux_unavailable", "notify-send binary not found")
        lvl = "critical" if urgency == "high" else "low" if urgency == "low" else "normal"
        try:
            subprocess.run(
                [binary, "-u", lvl, "-a", "Pacteus", safe_title, safe_body],
                check=False,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return NotificationResult(True, "notify-send", "Delivered via desktop notification daemon")
        except Exception as exc:
            return NotificationResult(False, "notify-send", str(exc))

    if sys_name.startswith("win"):
        return NotificationResult(False, "windows_desktop_shell", "Delegated to Electron/Windows desktop companion")

    return NotificationResult(False, "unsupported", f"No native notifier for {sys_name}")

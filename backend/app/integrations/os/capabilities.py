"""OS capability detection matrix across Linux (Wayland), Linux (X11), and Windows (TRD §13.2, §21.17)."""
from __future__ import annotations

import os
import platform
from dataclasses import asdict, dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class CapabilityEntry:
    status: str  # supported | limited | unsupported
    mechanism: str
    note: str


@dataclass(frozen=True)
class OSCapabilityMatrix:
    platform_profile: str  # linux_wayland | linux_x11 | windows | macos | unknown
    os_name: str
    display_session: str
    always_on_top: CapabilityEntry
    global_shortcut: CapabilityEntry
    absolute_window_placement: CapabilityEntry
    multi_monitor: CapabilityEntry
    startup_autostart: CapabilityEntry
    notifications: CapabilityEntry
    app_control: CapabilityEntry
    cross_app_screen_inspection: CapabilityEntry

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_os_capabilities(
    *,
    system_name: str | None = None,
    env: Mapping[str, str] | None = None,
) -> OSCapabilityMatrix:
    """Detect platform capabilities honestly without faking unsupported OS features."""
    sys_name = (system_name or platform.system()).lower()
    environment = env if env is not None else os.environ

    if sys_name.startswith("win"):
        return OSCapabilityMatrix(
            platform_profile="windows",
            os_name="Windows",
            display_session="win32",
            always_on_top=CapabilityEntry("supported", "Win32 HWND_TOPMOST", "Supported through native window flags"),
            global_shortcut=CapabilityEntry("supported", "RegisterHotKey", "Native global hotkey registration available"),
            absolute_window_placement=CapabilityEntry("supported", "SetWindowPos", "Generally available with DPI awareness"),
            multi_monitor=CapabilityEntry("supported", "Native display APIs", "Supports multi-monitor and DPI scaling"),
            startup_autostart=CapabilityEntry("supported", "Startup folder / HKCU Run", "Per-user login startup registration"),
            notifications=CapabilityEntry("supported", "Windows Toast Platform", "Native notification center integration"),
            app_control=CapabilityEntry("supported", "WM_CLOSE / Process metadata", "Graceful close via trusted registry only"),
            cross_app_screen_inspection=CapabilityEntry("supported", "Desktop Duplication / Screenpipe", "Requires explicit user consent"),
        )

    if sys_name == "linux":
        session_type = environment.get("XDG_SESSION_TYPE", "").lower()
        wayland_display = environment.get("WAYLAND_DISPLAY", "")
        x11_display = environment.get("DISPLAY", "")

        is_wayland = session_type == "wayland" or (bool(wayland_display) and session_type != "x11")
        if is_wayland:
            return OSCapabilityMatrix(
                platform_profile="linux_wayland",
                os_name="Linux",
                display_session="wayland",
                always_on_top=CapabilityEntry(
                    "limited",
                    "Compositor / toolkit hint",
                    "Compositor-dependent on Wayland; may be restricted by window manager",
                ),
                global_shortcut=CapabilityEntry(
                    "limited",
                    "XDG GlobalShortcuts Portal",
                    "Portal-dependent on Wayland; global hooks are not promised without portal support",
                ),
                absolute_window_placement=CapabilityEntry(
                    "unsupported",
                    "Compositor-controlled",
                    "Wayland restricts arbitrary client window coordinates; gracefully degraded",
                ),
                multi_monitor=CapabilityEntry(
                    "supported",
                    "Wayland outputs / fractional scaling",
                    "Handled by compositor and Electron/GTK Wayland backend",
                ),
                startup_autostart=CapabilityEntry(
                    "supported",
                    "XDG autostart & systemd --user",
                    "Per-user session autostart supported",
                ),
                notifications=CapabilityEntry(
                    "supported",
                    "Desktop Notification Daemon / Portal",
                    "Uses org.freedesktop.Notifications or notify-send",
                ),
                app_control=CapabilityEntry(
                    "limited",
                    "PID / desktop entry / SIGTERM",
                    "Trusted allowlist graceful SIGTERM only; Flatpak sandboxes may limit mapping",
                ),
                cross_app_screen_inspection=CapabilityEntry(
                    "limited",
                    "PipeWire / XDG ScreenCast Portal",
                    "Requires explicit portal consent; no silent cross-app screen capture",
                ),
            )

        return OSCapabilityMatrix(
            platform_profile="linux_x11",
            os_name="Linux",
            display_session=f"x11 ({x11_display or ':0'})",
            always_on_top=CapabilityEntry("supported", "EWMH _NET_WM_STATE_ABOVE", "Supported via X11 window-manager hints"),
            global_shortcut=CapabilityEntry("supported", "X11 GrabKey / Electron globalShortcut", "Supported subject to desktop environment"),
            absolute_window_placement=CapabilityEntry("supported", "X11 ConfigureWindow", "Usually available subject to WM"),
            multi_monitor=CapabilityEntry("supported", "XRandR", "Supported via XRandR display APIs"),
            startup_autostart=CapabilityEntry("supported", "XDG autostart & systemd --user", "Per-user session autostart supported"),
            notifications=CapabilityEntry("supported", "Desktop Notification Daemon", "Uses org.freedesktop.Notifications / notify-send"),
            app_control=CapabilityEntry("supported", "PID / WM_DELETE_WINDOW / SIGTERM", "Trusted allowlist graceful close only"),
            cross_app_screen_inspection=CapabilityEntry("supported", "X11 / ActivityWatch / Screenpipe", "Requires explicit user permission"),
        )

    return OSCapabilityMatrix(
        platform_profile="unknown",
        os_name=platform.system(),
        display_session="unknown",
        always_on_top=CapabilityEntry("limited", "Toolkit default", "Platform not explicitly profiled"),
        global_shortcut=CapabilityEntry("limited", "Toolkit default", "Platform not explicitly profiled"),
        absolute_window_placement=CapabilityEntry("limited", "Toolkit default", "Platform not explicitly profiled"),
        multi_monitor=CapabilityEntry("limited", "Toolkit default", "Platform not explicitly profiled"),
        startup_autostart=CapabilityEntry("unsupported", "Manual", "Configure login item manually"),
        notifications=CapabilityEntry("limited", "Toolkit default", "Best-effort notifications"),
        app_control=CapabilityEntry("unsupported", "Disabled", "Application control disabled on unprofiled OS"),
        cross_app_screen_inspection=CapabilityEntry("unsupported", "Disabled", "Screen inspection disabled on unprofiled OS"),
    )

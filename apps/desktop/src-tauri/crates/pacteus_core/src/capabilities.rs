use serde::{Deserialize, Serialize};
use std::collections::HashMap;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CapabilityStatus {
    Supported,
    Limited,
    Unsupported,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CapabilityDetail {
    pub status: CapabilityStatus,
    pub mechanism: String,
    pub note: String,
}

impl CapabilityDetail {
    pub fn new(status: CapabilityStatus, mechanism: &str, note: &str) -> Self {
        Self {
            status,
            mechanism: mechanism.to_string(),
            note: note.to_string(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DesktopCapabilities {
    pub profile: String,
    pub platform: String,
    pub session_type: String,
    pub always_on_top: CapabilityDetail,
    pub global_shortcut: CapabilityDetail,
    pub absolute_window_placement: CapabilityDetail,
    pub multi_monitor: CapabilityDetail,
    pub startup_autostart: CapabilityDetail,
    pub notifications: CapabilityDetail,
    pub system_tray: CapabilityDetail,
}

pub fn detect_for(os: &str, env: &HashMap<String, String>) -> DesktopCapabilities {
    if os == "windows" {
        return DesktopCapabilities {
            profile: "windows".into(),
            platform: os.into(),
            session_type: "win32".into(),
            always_on_top: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "Win32 HWND_TOPMOST",
                "Supported through native window flags",
            ),
            global_shortcut: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "RegisterHotKey",
                "Native global hotkey registration available",
            ),
            absolute_window_placement: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "SetWindowPos",
                "Generally available with DPI scaling",
            ),
            multi_monitor: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "Windows Display APIs",
                "Multi-monitor and DPI scaling supported",
            ),
            startup_autostart: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "Startup folder / HKCU Run",
                "Per-user login registration",
            ),
            notifications: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "Windows Notification Platform",
                "Native toast notifications",
            ),
            system_tray: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "Windows TrayIcon",
                "Native notification area icon",
            ),
        };
    }

    if os == "linux" {
        let xdg = env
            .get("XDG_SESSION_TYPE")
            .map(|s| s.to_lowercase())
            .unwrap_or_default();
        let has_wayland = env
            .get("WAYLAND_DISPLAY")
            .map(|s| !s.is_empty())
            .unwrap_or(false);
        let is_wayland = xdg == "wayland" || (has_wayland && xdg != "x11");

        if is_wayland {
            return DesktopCapabilities {
                profile: "linux_wayland".into(),
                platform: os.into(),
                session_type: "wayland".into(),
                always_on_top: CapabilityDetail::new(
                    CapabilityStatus::Limited,
                    "Compositor / GTK hint",
                    "Compositor-dependent on Wayland; may be restricted",
                ),
                global_shortcut: CapabilityDetail::new(
                    CapabilityStatus::Limited,
                    "XDG GlobalShortcuts Portal",
                    "Portal-dependent on Wayland; not promised without portal support",
                ),
                absolute_window_placement: CapabilityDetail::new(
                    CapabilityStatus::Unsupported,
                    "Compositor-controlled",
                    "Wayland restricts arbitrary client positioning; gracefully degraded",
                ),
                multi_monitor: CapabilityDetail::new(
                    CapabilityStatus::Supported,
                    "Wayland outputs",
                    "Handled by compositor with fractional scaling",
                ),
                startup_autostart: CapabilityDetail::new(
                    CapabilityStatus::Supported,
                    "XDG autostart & systemd --user",
                    "Per-user session autostart supported",
                ),
                notifications: CapabilityDetail::new(
                    CapabilityStatus::Supported,
                    "Desktop Notification Portal",
                    "Uses org.freedesktop.Notifications / portal",
                ),
                system_tray: CapabilityDetail::new(
                    CapabilityStatus::Limited,
                    "StatusNotifierItem / Ayatana",
                    "Depends on compositor tray extension",
                ),
            };
        }

        return DesktopCapabilities {
            profile: "linux_x11".into(),
            platform: os.into(),
            session_type: "x11".into(),
            always_on_top: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "EWMH _NET_WM_STATE_ABOVE",
                "Supported via X11 window manager hints",
            ),
            global_shortcut: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "X11 GrabKey",
                "Supported subject to desktop environment",
            ),
            absolute_window_placement: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "X11 ConfigureWindow",
                "Available subject to window manager",
            ),
            multi_monitor: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "XRandR",
                "Supported via XRandR display APIs",
            ),
            startup_autostart: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "XDG autostart & systemd --user",
                "Per-user session autostart supported",
            ),
            notifications: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "Desktop Notification Daemon",
                "Uses org.freedesktop.Notifications",
            ),
            system_tray: CapabilityDetail::new(
                CapabilityStatus::Supported,
                "AppIndicator / X11 tray",
                "System tray icon supported",
            ),
        };
    }

    DesktopCapabilities {
        profile: os.into(),
        platform: os.into(),
        session_type: os.into(),
        always_on_top: CapabilityDetail::new(CapabilityStatus::Limited, "Toolkit default", "Platform default"),
        global_shortcut: CapabilityDetail::new(CapabilityStatus::Limited, "Toolkit default", "Platform default"),
        absolute_window_placement: CapabilityDetail::new(CapabilityStatus::Limited, "Toolkit default", "Platform default"),
        multi_monitor: CapabilityDetail::new(CapabilityStatus::Supported, "Toolkit API", "Multi-display"),
        startup_autostart: CapabilityDetail::new(CapabilityStatus::Limited, "Manual", "Manual login item"),
        notifications: CapabilityDetail::new(CapabilityStatus::Supported, "OS Notification Center", "Native notifications"),
        system_tray: CapabilityDetail::new(CapabilityStatus::Supported, "TrayIcon", "System tray"),
    }
}

pub fn detect_current() -> DesktopCapabilities {
    let env_map: HashMap<String, String> = std::env::vars().collect();
    detect_for(std::env::consts::OS, &env_map)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_linux_wayland_honestly() {
        let mut env = HashMap::new();
        env.insert("XDG_SESSION_TYPE".into(), "wayland".into());
        env.insert("WAYLAND_DISPLAY".into(), "wayland-0".into());
        let caps = detect_for("linux", &env);
        assert_eq!(caps.profile, "linux_wayland");
        assert_eq!(caps.absolute_window_placement.status, CapabilityStatus::Unsupported);
        assert_eq!(caps.global_shortcut.status, CapabilityStatus::Limited);
    }

    #[test]
    fn detects_linux_x11_capabilities() {
        let mut env = HashMap::new();
        env.insert("XDG_SESSION_TYPE".into(), "x11".into());
        env.insert("DISPLAY".into(), ":0".into());
        let caps = detect_for("linux", &env);
        assert_eq!(caps.profile, "linux_x11");
        assert_eq!(caps.absolute_window_placement.status, CapabilityStatus::Supported);
        assert_eq!(caps.always_on_top.status, CapabilityStatus::Supported);
    }

    #[test]
    fn detects_windows_capabilities() {
        let env = HashMap::new();
        let caps = detect_for("windows", &env);
        assert_eq!(caps.profile, "windows");
        assert_eq!(caps.global_shortcut.status, CapabilityStatus::Supported);
        assert_eq!(caps.always_on_top.status, CapabilityStatus::Supported);
    }
}

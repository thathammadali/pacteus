//! Moving the mouse, clicking and typing for the screen assistant.
//!
//! Backends, chosen by `pick`:
//! - `portal`: the xdg-desktop-portal RemoteDesktop interface. Works on GNOME and KDE Wayland. The first approval shows a
//!   system dialog; Pacteus asks the portal to remember it and keeps the (single-use) restore token in
//!   `~/.config/pacteus/portal-restore.json`, so later sessions start without a dialog.
//! - `xdotool`: on X11 sessions, no approval needed.
//! - `ydotool`: any session where `ydotoold` runs (needs /dev/uinput); no approval dialog. Pointer positioning is
//!   best effort because uinput absolute ranges differ between setups.
//!
//! Coordinates arrive as fractions (0..1) of the screenshot, i.e. of the monitor Screenpipe captured.

use serde::Serialize;
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Button {
    Left,
    Right,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Portal,
    Xdotool,
    Ydotool,
}

impl Kind {
    pub fn label(self) -> &'static str {
        match self {
            Kind::Portal => "desktop portal",
            Kind::Xdotool => "xdotool",
            Kind::Ydotool => "ydotool",
        }
    }
}

// ------------------------------------------------------------------------------------------------ key names
/// X11 keysym for a named key, or for a single character.
pub fn keysym(name: &str) -> Option<i32> {
    let n = name.to_ascii_lowercase();
    let fixed = match n.as_str() {
        "enter" | "return" => 0xff0d,
        "tab" => 0xff09,
        "escape" | "esc" => 0xff1b,
        "backspace" => 0xff08,
        "delete" => 0xffff,
        "space" => 0x20,
        "up" => 0xff52,
        "down" => 0xff54,
        "left" => 0xff51,
        "right" => 0xff53,
        "home" => 0xff50,
        "end" => 0xff57,
        "pageup" => 0xff55,
        "pagedown" => 0xff56,
        "ctrl" | "control" => 0xffe3,
        "shift" => 0xffe1,
        "alt" => 0xffe9,
        _ => 0,
    };
    if fixed != 0 {
        return Some(fixed);
    }
    if let Some(num) = n.strip_prefix('f').and_then(|d| d.parse::<i32>().ok()) {
        if (1..=12).contains(&num) {
            return Some(0xffbe + num - 1);
        }
    }
    let mut chars = name.chars();
    let c = chars.next()?;
    if chars.next().is_some() {
        return None;
    }
    Some(char_keysym(c))
}

/// Keysym for one typed character. Latin-1 keeps its code point; everything else uses the Unicode keysym range.
pub fn char_keysym(c: char) -> i32 {
    match c {
        '\n' | '\r' => 0xff0d,
        '\t' => 0xff09,
        c if (c as u32) < 0x100 => c as i32,
        c => (0x0100_0000 + c as u32) as i32,
    }
}

/// "ctrl+shift+t" -> (["ctrl","shift"], "t")
pub fn split_combo(combo: &str) -> Option<(Vec<String>, String)> {
    let parts: Vec<String> = combo.split('+').map(|p| p.trim().to_ascii_lowercase()).filter(|p| !p.is_empty()).collect();
    let (key, mods) = parts.split_last()?;
    Some((mods.to_vec(), key.clone()))
}

// ------------------------------------------------------------------------------------------------ restore token
pub fn token_path(cfg_root: &Path) -> PathBuf {
    cfg_root.join("pacteus").join("portal-restore.json")
}

pub fn load_token(path: &Path) -> Option<String> {
    let v: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(path).ok()?).ok()?;
    v.get("token").and_then(|t| t.as_str()).map(str::to_owned).filter(|t| !t.is_empty())
}

pub fn save_token(path: &Path, token: &str) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    std::fs::write(path, serde_json::json!({ "token": token }).to_string())?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))?;
    }
    Ok(())
}

pub fn forget_token(path: &Path) {
    let _ = std::fs::remove_file(path);
}

// ------------------------------------------------------------------------------------------------ availability
pub fn which(bin: &str) -> Option<PathBuf> {
    let paths = std::env::var_os("PATH")?;
    std::env::split_paths(&paths).map(|d| d.join(bin)).find(|p| p.is_file())
}

pub fn session_is_x11() -> bool {
    std::env::var("XDG_SESSION_TYPE").map(|v| v.eq_ignore_ascii_case("x11")).unwrap_or(false)
        || (std::env::var_os("WAYLAND_DISPLAY").is_none() && std::env::var_os("DISPLAY").is_some())
}

/// Backends to try, best first, for the user's preference ("auto" | "portal" | "xdotool" | "ydotool").
pub fn order(pref: &str, x11: bool, has_xdotool: bool, has_ydotool: bool) -> Vec<Kind> {
    match pref {
        "portal" => vec![Kind::Portal],
        "xdotool" => vec![Kind::Xdotool],
        "ydotool" => vec![Kind::Ydotool],
        _ => {
            let mut v = Vec::new();
            if x11 && has_xdotool {
                v.push(Kind::Xdotool);
            }
            if cfg!(target_os = "linux") {
                v.push(Kind::Portal);
            }
            if has_ydotool {
                v.push(Kind::Ydotool);
            }
            v
        }
    }
}

// ------------------------------------------------------------------------------------------------ control handle
pub struct Control {
    inner: Inner,
}

enum Inner {
    #[cfg(target_os = "linux")]
    Portal(portal::Portal),
    Cmd(CmdTool),
}

/// Command-line tools (xdotool, ydotool) acting on a monitor of known size.
struct CmdTool {
    kind: Kind,
    width: i32,
    height: i32,
}

impl Control {
    pub fn kind(&self) -> Kind {
        match &self.inner {
            #[cfg(target_os = "linux")]
            Inner::Portal(_) => Kind::Portal,
            Inner::Cmd(c) => c.kind,
        }
    }

    /// Where the controlled monitor sits on the desktop: (x, y, width, height) in logical pixels, when known.
    pub fn monitor(&self) -> Option<(i32, i32, i32, i32)> {
        match &self.inner {
            #[cfg(target_os = "linux")]
            Inner::Portal(p) => Some((p.pos.0, p.pos.1, p.size.0, p.size.1)),
            Inner::Cmd(_) => None,
        }
    }

    /// Opens the best available backend. `screen` is the primary monitor size (for the command-line tools).
    pub async fn open(pref: &str, cfg_root: &Path, screen: (i32, i32)) -> Result<Control, String> {
        let kinds = order(pref, session_is_x11(), which("xdotool").is_some(), which("ydotool").is_some());
        if kinds.is_empty() {
            return Err("No way to control the mouse here. Install xdotool (X11) or ydotool, or use a desktop with the RemoteDesktop portal.".into());
        }
        let mut last = String::new();
        for k in kinds {
            match k {
                #[cfg(target_os = "linux")]
                Kind::Portal => match portal::Portal::open(&token_path(cfg_root)).await {
                    Ok(p) => return Ok(Control { inner: Inner::Portal(p) }),
                    Err(e) => last = e,
                },
                #[cfg(not(target_os = "linux"))]
                Kind::Portal => last = "The desktop portal is only available on Linux.".into(),
                Kind::Xdotool | Kind::Ydotool => {
                    let bin = if k == Kind::Xdotool { "xdotool" } else { "ydotool" };
                    if which(bin).is_none() {
                        last = format!("{bin} is not installed.");
                        continue;
                    }
                    return Ok(Control { inner: Inner::Cmd(CmdTool { kind: k, width: screen.0.max(1), height: screen.1.max(1) }) });
                }
            }
        }
        Err(last)
    }

    pub async fn move_to(&self, nx: f64, ny: f64) -> Result<(), String> {
        match &self.inner {
            #[cfg(target_os = "linux")]
            Inner::Portal(p) => p.move_to(nx, ny).await,
            Inner::Cmd(c) => c.move_to(nx, ny).await,
        }
    }

    pub async fn click(&self, nx: f64, ny: f64, button: Button, count: u32) -> Result<(), String> {
        self.move_to(nx, ny).await?;
        tokio::time::sleep(Duration::from_millis(60)).await;
        for i in 0..count.max(1) {
            if i > 0 {
                tokio::time::sleep(Duration::from_millis(70)).await;
            }
            match &self.inner {
                #[cfg(target_os = "linux")]
                Inner::Portal(p) => p.click(button).await?,
                Inner::Cmd(c) => c.click(button).await?,
            }
        }
        Ok(())
    }

    pub async fn type_text(&self, text: &str) -> Result<(), String> {
        match &self.inner {
            #[cfg(target_os = "linux")]
            Inner::Portal(p) => p.type_text(text).await,
            Inner::Cmd(c) => c.type_text(text).await,
        }
    }

    pub async fn key(&self, combo: &str) -> Result<(), String> {
        match &self.inner {
            #[cfg(target_os = "linux")]
            Inner::Portal(p) => p.key(combo).await,
            Inner::Cmd(c) => c.key(combo).await,
        }
    }

    pub async fn scroll(&self, down: bool, notches: i32) -> Result<(), String> {
        match &self.inner {
            #[cfg(target_os = "linux")]
            Inner::Portal(p) => p.scroll(down, notches).await,
            Inner::Cmd(c) => c.scroll(down, notches).await,
        }
    }

    pub async fn close(self) {
        #[cfg(target_os = "linux")]
        if let Inner::Portal(p) = self.inner {
            p.close().await;
        }
    }
}

// ------------------------------------------------------------------------------------------------ xdotool / ydotool
impl CmdTool {
    async fn run(&self, args: Vec<String>) -> Result<(), String> {
        let bin = if self.kind == Kind::Xdotool { "xdotool" } else { "ydotool" };
        let out = tauri::async_runtime::spawn_blocking({
            let bin = bin.to_string();
            move || std::process::Command::new(&bin).args(&args).output()
        })
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| format!("{bin} could not start: {e}"))?;
        if out.status.success() {
            Ok(())
        } else {
            let err = String::from_utf8_lossy(&out.stderr);
            Err(format!("{bin} failed: {}", err.lines().next().unwrap_or("unknown error")))
        }
    }

    fn px(&self, nx: f64, ny: f64) -> (i32, i32) {
        (
            (nx.clamp(0.0, 1.0) * (self.width - 1) as f64).round() as i32,
            (ny.clamp(0.0, 1.0) * (self.height - 1) as f64).round() as i32,
        )
    }

    async fn move_to(&self, nx: f64, ny: f64) -> Result<(), String> {
        let (x, y) = self.px(nx, ny);
        if self.kind == Kind::Xdotool {
            self.run(vec!["mousemove".into(), x.to_string(), y.to_string()]).await
        } else {
            self.run(vec!["mousemove".into(), "--absolute".into(), "-x".into(), x.to_string(), "-y".into(), y.to_string()]).await
        }
    }

    async fn click(&self, b: Button) -> Result<(), String> {
        if self.kind == Kind::Xdotool {
            self.run(vec!["click".into(), if b == Button::Left { "1" } else { "3" }.into()]).await
        } else {
            self.run(vec!["click".into(), if b == Button::Left { "0xC0" } else { "0xC1" }.into()]).await
        }
    }

    async fn type_text(&self, text: &str) -> Result<(), String> {
        if self.kind == Kind::Xdotool {
            self.run(vec!["type".into(), "--delay".into(), "8".into(), "--".into(), text.into()]).await
        } else {
            self.run(vec!["type".into(), "--".into(), text.into()]).await
        }
    }

    async fn key(&self, combo: &str) -> Result<(), String> {
        let (mods, key) = split_combo(combo).ok_or("Empty key")?;
        if self.kind == Kind::Xdotool {
            let mut names: Vec<String> = mods.iter().map(|m| if m == "ctrl" { "ctrl".to_string() } else { m.clone() }).collect();
            names.push(match key.as_str() {
                "enter" => "Return".into(),
                "escape" => "Escape".into(),
                "pageup" => "Prior".into(),
                "pagedown" => "Next".into(),
                k if k.len() > 1 => {
                    let mut c = k.chars();
                    c.next().map(|f| f.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default()
                }
                k => k.into(),
            });
            self.run(vec!["key".into(), names.join("+")]).await
        } else {
            let mut seq: Vec<String> = Vec::new();
            let codes: Vec<u32> = mods.iter().chain(std::iter::once(&key)).filter_map(|k| evdev_code(k)).collect();
            if codes.len() != mods.len() + 1 {
                return Err(format!("ydotool does not know the key '{combo}'."));
            }
            seq.extend(codes.iter().map(|c| format!("{c}:1")));
            seq.extend(codes.iter().rev().map(|c| format!("{c}:0")));
            let mut args = vec!["key".to_string()];
            args.extend(seq);
            self.run(args).await
        }
    }

    async fn scroll(&self, down: bool, notches: i32) -> Result<(), String> {
        let n = notches.max(1);
        if self.kind == Kind::Xdotool {
            self.run(vec!["click".into(), "--repeat".into(), n.to_string(), if down { "5" } else { "4" }.into()]).await
        } else {
            self.run(vec!["mousemove".into(), "--wheel".into(), "-x".into(), "0".into(), "-y".into(), (if down { -n } else { n }).to_string()]).await
        }
    }
}

/// Linux evdev key codes for the keys the assistant may press.
pub fn evdev_code(name: &str) -> Option<u32> {
    const LETTERS: [u32; 26] = [30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44];
    let n = name.to_ascii_lowercase();
    Some(match n.as_str() {
        "ctrl" => 29,
        "shift" => 42,
        "alt" => 56,
        "enter" => 28,
        "tab" => 15,
        "escape" => 1,
        "space" => 57,
        "backspace" => 14,
        "delete" => 111,
        "up" => 103,
        "down" => 108,
        "left" => 105,
        "right" => 106,
        "home" => 102,
        "end" => 107,
        "pageup" => 104,
        "pagedown" => 109,
        "0" => 11,
        d if d.len() == 1 && d.as_bytes()[0].is_ascii_digit() => 1 + (d.as_bytes()[0] - b'0') as u32,
        l if l.len() == 1 && l.as_bytes()[0].is_ascii_lowercase() => LETTERS[(l.as_bytes()[0] - b'a') as usize],
        f if f.starts_with('f') => match f[1..].parse::<u32>().ok()? {
            n @ 1..=10 => 58 + n,
            11 => 87,
            12 => 88,
            _ => return None,
        },
        _ => return None,
    })
}

// ------------------------------------------------------------------------------------------------ portal
#[cfg(target_os = "linux")]
mod portal {
    use super::*;
    use ashpd::desktop::remote_desktop::{Axis, DeviceType, KeyState, RemoteDesktop, SelectDevicesOptions};
    use ashpd::desktop::screencast::{CursorMode, Screencast, SelectSourcesOptions, SourceType};
    use ashpd::desktop::{PersistMode, Session};

    pub struct Portal {
        rd: RemoteDesktop,
        session: Session<RemoteDesktop>,
        stream: u32,
        pub size: (i32, i32),
        pub pos: (i32, i32),
    }

    fn explain(e: ashpd::Error) -> String {
        let t = e.to_string();
        if t.to_lowercase().contains("cancel") {
            "You declined desktop control in the system dialog.".to_string()
        } else {
            format!("The desktop portal refused remote control: {t}")
        }
    }

    impl Portal {
        /// Asks for pointer and keyboard on one monitor. With a saved restore token GNOME skips the dialog.
        pub async fn open(token_file: &Path) -> Result<Portal, String> {
            let rd = RemoteDesktop::new().await.map_err(|_| "This desktop has no RemoteDesktop portal (xdg-desktop-portal).".to_string())?;
            let sc = Screencast::new().await.map_err(|_| "This desktop has no ScreenCast portal.".to_string())?;
            let session = rd.create_session(Default::default()).await.map_err(explain)?;
            let saved = load_token(token_file);
            rd.select_devices(
                &session,
                SelectDevicesOptions::default()
                    .set_devices(DeviceType::KEYBOARD | DeviceType::POINTER)
                    .set_persist_mode(PersistMode::ExplicitlyRevoked)
                    .set_restore_token(saved.as_deref()),
            )
            .await
            .map_err(explain)?;
            sc.select_sources(
                &session,
                SelectSourcesOptions::default().set_cursor_mode(CursorMode::HIDDEN).set_sources(SourceType::MONITOR).set_multiple(false),
            )
            .await
            .map_err(explain)?;
            let started = tokio::time::timeout(Duration::from_secs(120), async {
                rd.start(&session, None, Default::default()).await?.response()
            })
            .await
            .map_err(|_| "Nobody answered the system approval dialog.".to_string())?
            .map_err(explain)?;
            if let Some(t) = started.restore_token() {
                // Tokens are single use: keep the fresh one for next time.
                let _ = save_token(token_file, t);
            }
            let stream = started.streams().first().ok_or("The portal did not share a monitor.")?;
            let size = stream.size().ok_or("The portal did not report the monitor size.")?;
            Ok(Portal { rd, session, stream: stream.pipe_wire_node_id(), size, pos: stream.position().unwrap_or((0, 0)) })
        }

        pub async fn move_to(&self, nx: f64, ny: f64) -> Result<(), String> {
            let (w, h) = (self.size.0 as f64, self.size.1 as f64);
            self.rd
                .notify_pointer_motion_absolute(&self.session, self.stream, nx.clamp(0.0, 1.0) * (w - 1.0), ny.clamp(0.0, 1.0) * (h - 1.0), Default::default())
                .await
                .map_err(explain)
        }

        pub async fn click(&self, b: Button) -> Result<(), String> {
            let code = if b == Button::Left { 0x110 } else { 0x111 };
            self.rd.notify_pointer_button(&self.session, code, KeyState::Pressed, Default::default()).await.map_err(explain)?;
            tokio::time::sleep(Duration::from_millis(40)).await;
            self.rd.notify_pointer_button(&self.session, code, KeyState::Released, Default::default()).await.map_err(explain)
        }

        async fn tap(&self, sym: i32) -> Result<(), String> {
            self.rd.notify_keyboard_keysym(&self.session, sym, KeyState::Pressed, Default::default()).await.map_err(explain)?;
            self.rd.notify_keyboard_keysym(&self.session, sym, KeyState::Released, Default::default()).await.map_err(explain)
        }

        pub async fn type_text(&self, text: &str) -> Result<(), String> {
            for c in text.chars() {
                self.tap(char_keysym(c)).await?;
                tokio::time::sleep(Duration::from_millis(8)).await;
            }
            Ok(())
        }

        pub async fn key(&self, combo: &str) -> Result<(), String> {
            let (mods, key) = split_combo(combo).ok_or("Empty key")?;
            let mut held = Vec::new();
            for m in &mods {
                let sym = keysym(m).ok_or_else(|| format!("Unknown modifier '{m}'"))?;
                self.rd.notify_keyboard_keysym(&self.session, sym, KeyState::Pressed, Default::default()).await.map_err(explain)?;
                held.push(sym);
            }
            let result = match keysym(&key) {
                Some(sym) => self.tap(sym).await,
                None => Err(format!("Unknown key '{key}'")),
            };
            for sym in held.into_iter().rev() {
                let _ = self.rd.notify_keyboard_keysym(&self.session, sym, KeyState::Released, Default::default()).await;
            }
            result
        }

        pub async fn scroll(&self, down: bool, notches: i32) -> Result<(), String> {
            self.rd
                .notify_pointer_axis_discrete(&self.session, Axis::Vertical, if down { notches.max(1) } else { -notches.max(1) }, Default::default())
                .await
                .map_err(explain)
        }

        pub async fn close(self) {
            let _ = self.session.close().await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keysyms_for_names_and_characters() {
        assert_eq!(keysym("Enter"), Some(0xff0d));
        assert_eq!(keysym("F5"), Some(0xffc2));
        assert_eq!(keysym("a"), Some('a' as i32));
        assert_eq!(keysym("ctrl"), Some(0xffe3));
        assert_eq!(keysym("nonsense"), None);
        assert_eq!(char_keysym('é'), 0xe9);
        assert_eq!(char_keysym('€'), 0x0100_20ac);
        assert_eq!(char_keysym('\n'), 0xff0d);
    }

    #[test]
    fn combos_split_into_modifiers_and_key() {
        assert_eq!(split_combo("ctrl+shift+t"), Some((vec!["ctrl".into(), "shift".into()], "t".into())));
        assert_eq!(split_combo("Enter"), Some((vec![], "enter".into())));
        assert_eq!(split_combo("  "), None);
    }

    #[test]
    fn backend_order_prefers_no_prompt_tools_on_x11() {
        assert_eq!(order("auto", true, true, true), vec![Kind::Xdotool, Kind::Portal, Kind::Ydotool]);
        assert_eq!(order("auto", false, true, false), vec![Kind::Portal]);
        assert_eq!(order("ydotool", false, false, false), vec![Kind::Ydotool]);
    }

    #[test]
    fn evdev_codes() {
        assert_eq!(evdev_code("a"), Some(30));
        assert_eq!(evdev_code("1"), Some(2));
        assert_eq!(evdev_code("0"), Some(11));
        assert_eq!(evdev_code("f1"), Some(59));
        assert_eq!(evdev_code("f12"), Some(88));
        assert_eq!(evdev_code("ctrl"), Some(29));
        assert_eq!(evdev_code("super"), None);
    }

    #[test]
    fn restore_token_round_trips_and_is_private() {
        let dir = std::env::temp_dir().join(format!("pacteus-token-{}", std::process::id()));
        let path = token_path(&dir);
        assert_eq!(load_token(&path), None);
        save_token(&path, "abc-123").unwrap();
        assert_eq!(load_token(&path).as_deref(), Some("abc-123"));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        }
        forget_token(&path);
        assert_eq!(load_token(&path), None);
        let _ = std::fs::remove_dir_all(&dir);
    }
}

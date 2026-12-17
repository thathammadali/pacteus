use crate::AppState;
use pacteus_core::state::{save_window_state, AppWindowState, WindowInput};
use gdk::WindowState;
use gtk::prelude::{GtkWindowExt, WidgetExt};
use std::io::{BufRead, BufReader};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;
use tauri::{AppHandle, Manager, PhysicalPosition, WebviewWindow};

const GNOME_TRACKER_DEST: &str = "org.gnome.Shell";
const GNOME_TRACKER_PATH: &str = "/org/gnome/Shell/Extensions/PacteusWindowTracker";
const GNOME_TRACKER_IFACE: &str = "org.gnome.Shell.Extensions.PacteusWindowTracker";
const LEGACY_TRACKER_PATH: &str = "/org/gnome/Shell/Extensions/PersonalOSWindowTracker";
const LEGACY_TRACKER_IFACE: &str = "org.gnome.Shell.Extensions.PersonalOSWindowTracker";

fn is_wayland() -> bool {
    std::env::var("WAYLAND_DISPLAY")
        .map(|v| !v.is_empty())
        .unwrap_or(false)
}

fn is_gnome_wayland() -> bool {
    if !is_wayland() {
        return false;
    }
    std::env::var("XDG_CURRENT_DESKTOP")
        .map(|v| v.to_ascii_lowercase().contains("gnome"))
        .unwrap_or(false)
}

fn parse_minimized_signal(line: &str, own_pid: u32) -> Option<bool> {
    if !line.contains("MainWindowMinimizedChanged") {
        return None;
    }
    let start = line.find('(')?;
    let end = line.rfind(')')?;
    if end <= start {
        return None;
    }
    let inner = &line[start + 1..end];
    let mut parts = inner.split(',');
    let pid_part = parts.next()?.trim();
    let flag_part = parts.next()?.trim();

    let pid_str = pid_part.strip_prefix("uint32").unwrap_or(pid_part).trim();
    let pid: u32 = pid_str.parse().ok()?;
    if pid != own_pid {
        return None;
    }

    match flag_part.strip_prefix("boolean").unwrap_or(flag_part).trim() {
        "true" => Some(true),
        "false" => Some(false),
        _ => None,
    }
}

fn resolve_gnome_tracker_target() -> (&'static str, &'static str) {
    static CACHED_TARGET: std::sync::Mutex<Option<(bool, std::time::Instant)>> =
        std::sync::Mutex::new(None);
    if let Ok(guard) = CACHED_TARGET.lock() {
        if let Some((has_pacteus, ts)) = *guard {
            if has_pacteus || ts.elapsed() < Duration::from_secs(30) {
                return if has_pacteus {
                    (GNOME_TRACKER_PATH, GNOME_TRACKER_IFACE)
                } else {
                    (LEGACY_TRACKER_PATH, LEGACY_TRACKER_IFACE)
                };
            }
        }
    }
    let ok = Command::new("gdbus")
        .args([
            "introspect",
            "--session",
            "--dest",
            GNOME_TRACKER_DEST,
            "--object-path",
            GNOME_TRACKER_PATH,
        ])
        .output()
        .ok()
        .map(|o| o.status.success() && String::from_utf8_lossy(&o.stdout).contains(GNOME_TRACKER_IFACE))
        .unwrap_or(false);
    if let Ok(mut guard) = CACHED_TARGET.lock() {
        *guard = Some((ok, std::time::Instant::now()));
    }
    if ok {
        (GNOME_TRACKER_PATH, GNOME_TRACKER_IFACE)
    } else {
        (LEGACY_TRACKER_PATH, LEGACY_TRACKER_IFACE)
    }
}

fn sync_companion_title_for_gnome_tracker(comp: &WebviewWindow) {
    if !is_gnome_wayland() {
        return;
    }
    let (_, iface) = resolve_gnome_tracker_target();
    let desired_title = if iface == LEGACY_TRACKER_IFACE {
        "Personal OS Companion"
    } else {
        "Pacteus Companion"
    };
    if comp.title().ok().as_deref() != Some(desired_title) {
        let _ = comp.set_title(desired_title);
    }
}

fn spawn_gnome_minimize_listener(app: AppHandle) {
    if !is_gnome_wayland() {
        return;
    }
    let own_pid = std::process::id();
    std::thread::spawn(move || {
        let (tracker_path, _) = resolve_gnome_tracker_target();
        let Ok(mut child) = Command::new("gdbus")
            .args([
                "monitor",
                "--session",
                "--dest",
                GNOME_TRACKER_DEST,
                "--object-path",
                tracker_path,
            ])
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
        else {
            return;
        };

        let Some(stdout) = child.stdout.take() else {
            let _ = child.kill();
            return;
        };

        let reader = BufReader::new(stdout);
        for line in reader.lines().map_while(Result::ok) {
            if let Some(minimized) = parse_minimized_signal(&line, own_pid) {
                if let Some(state) = app.try_state::<AppState>() {
                    let input = if minimized {
                        WindowInput::MainMinimizedNative
                    } else {
                        WindowInput::MainRestoredNative
                    };
                    state.window_controller.dispatch(&app, input);
                } else {
                    break;
                }
            }
        }
        let _ = child.kill();
        let _ = child.wait();
    });
}

fn notify_gnome_companion_above_with_force(always_on_top: bool, force: bool) {
    if !is_gnome_wayland() {
        return;
    }
    static LAST_ABOVE_CALL: std::sync::Mutex<Option<(bool, std::time::Instant)>> =
        std::sync::Mutex::new(None);
    if !force {
        if let Ok(guard) = LAST_ABOVE_CALL.lock() {
            let now = std::time::Instant::now();
            if let Some((prev_val, prev_ts)) = *guard {
                if prev_val == always_on_top
                    && now.duration_since(prev_ts) < Duration::from_millis(1200)
                {
                    return;
                }
            }
        }
    }
    let pid_arg = std::process::id().to_string();
    let above_arg = if always_on_top { "true" } else { "false" };
    std::thread::spawn(move || {
        let try_call = || -> bool {
            for (path, iface) in [
                (GNOME_TRACKER_PATH, GNOME_TRACKER_IFACE),
                (LEGACY_TRACKER_PATH, LEGACY_TRACKER_IFACE),
            ] {
                let method = format!("{iface}.SetCompanionAbove");
                if let Ok(out) = Command::new("gdbus")
                    .args([
                        "call",
                        "--session",
                        "--dest",
                        GNOME_TRACKER_DEST,
                        "--object-path",
                        path,
                        "--method",
                        &method,
                        &pid_arg,
                        above_arg,
                    ])
                    .stderr(Stdio::null())
                    .output()
                {
                    if out.status.success() && String::from_utf8_lossy(&out.stdout).contains("true") {
                        return true;
                    }
                }
            }
            false
        };
        let mut applied = try_call();
        if !applied {
            std::thread::sleep(Duration::from_millis(250));
            applied = try_call();
        }
        if applied {
            if let Ok(mut guard) = LAST_ABOVE_CALL.lock() {
                *guard = Some((always_on_top, std::time::Instant::now()));
            }
        }
    });
}

fn notify_gnome_companion_above(always_on_top: bool) {
    notify_gnome_companion_above_with_force(always_on_top, false);
}

fn parse_companion_geometry_json(raw: &str) -> Option<(f64, f64)> {
    let start = raw.find('{')?;
    let end = raw.rfind('}')?;
    if end <= start {
        return None;
    }
    let val: serde_json::Value = serde_json::from_str(&raw[start..=end]).ok()?;
    let x = val.get("x").and_then(|v| v.as_f64())?;
    let y = val.get("y").and_then(|v| v.as_f64())?;
    Some((x, y))
}

pub fn get_gnome_companion_position() -> Option<(f64, f64)> {
    if !is_gnome_wayland() {
        return None;
    }
    let pid_arg = std::process::id().to_string();
    for (path, iface) in [
        (GNOME_TRACKER_PATH, GNOME_TRACKER_IFACE),
        (LEGACY_TRACKER_PATH, LEGACY_TRACKER_IFACE),
    ] {
        let method = format!("{iface}.GetCompanionGeometry");
        if let Ok(out) = Command::new("gdbus")
            .args([
                "call",
                "--session",
                "--dest",
                GNOME_TRACKER_DEST,
                "--object-path",
                path,
                "--method",
                &method,
                &pid_arg,
            ])
            .stderr(Stdio::null())
            .output()
        {
            if out.status.success() {
                if let Some(pos) = parse_companion_geometry_json(&String::from_utf8_lossy(&out.stdout))
                {
                    return Some(pos);
                }
            }
        }
    }
    None
}

pub fn notify_gnome_companion_position(x: i32, y: i32) {
    if !is_gnome_wayland() {
        return;
    }
    let pid_arg = std::process::id().to_string();
    let x_arg = x.to_string();
    let y_arg = y.to_string();
    std::thread::spawn(move || {
        let try_call = || -> bool {
            for (path, iface) in [
                (GNOME_TRACKER_PATH, GNOME_TRACKER_IFACE),
                (LEGACY_TRACKER_PATH, LEGACY_TRACKER_IFACE),
            ] {
                let method = format!("{iface}.SetCompanionPosition");
                if let Ok(out) = Command::new("gdbus")
                    .args([
                        "call",
                        "--session",
                        "--dest",
                        GNOME_TRACKER_DEST,
                        "--object-path",
                        path,
                        "--method",
                        &method,
                        &pid_arg,
                        &x_arg,
                        &y_arg,
                    ])
                    .stderr(Stdio::null())
                    .output()
                {
                    if out.status.success() && String::from_utf8_lossy(&out.stdout).contains("true")
                    {
                        return true;
                    }
                }
            }
            false
        };
        if !try_call() {
            std::thread::sleep(Duration::from_millis(200));
            let _ = try_call();
        }
    });
}

pub fn capture_floating_position(app: &AppHandle, comp: &WebviewWindow) {
    let pos_opt = if is_wayland() {
        get_gnome_companion_position()
    } else {
        comp.outer_position()
            .ok()
            .map(|p| (p.x as f64, p.y as f64))
    };
    let Some((x, y)) = pos_opt else {
        return;
    };
    let Some(state) = app.try_state::<AppState>() else {
        return;
    };
    let (snapshot, state_file, my_gen, gen_ref) = {
        let mut ws = state.window_state.lock().unwrap();
        ws.x = Some(x);
        ws.y = Some(y);
        if let Ok(Some(monitor)) = comp.current_monitor() {
            ws.display_id = monitor.name().cloned();
        }
        let next_gen = state.persist_gen.fetch_add(1, Ordering::AcqRel) + 1;
        (
            ws.clone(),
            state.state_file.clone(),
            next_gen,
            Arc::clone(&state.persist_gen),
        )
    };
    tauri::async_runtime::spawn_blocking(move || {
        if gen_ref.load(Ordering::Acquire) == my_gen {
            let _ = save_window_state(&state_file, &snapshot);
        }
    });
}

pub fn schedule_capture_floating_position(app: &AppHandle) {
    if !is_gnome_wayland() {
        return;
    }
    let app_clone = app.clone();
    std::thread::spawn(move || {
        let Some(pos) = get_gnome_companion_position() else {
            return;
        };
        let Some(state) = app_clone.try_state::<AppState>() else {
            return;
        };
        let (snapshot, state_file, my_gen, gen_ref) = {
            let mut ws = state.window_state.lock().unwrap();
            ws.x = Some(pos.0);
            ws.y = Some(pos.1);
            let next_gen = state.persist_gen.fetch_add(1, Ordering::AcqRel) + 1;
            (
                ws.clone(),
                state.state_file.clone(),
                next_gen,
                Arc::clone(&state.persist_gen),
            )
        };
        if gen_ref.load(Ordering::Acquire) == my_gen {
            let _ = save_window_state(&state_file, &snapshot);
        }
    });
}

pub fn restore_floating_position(app: &AppHandle, comp: &WebviewWindow) {
    let saved = app
        .try_state::<AppState>()
        .and_then(|s| {
            let ws = s.window_state.lock().unwrap();
            ws.x.zip(ws.y)
        });
    let Some((x, y)) = saved else {
        return;
    };
    if !is_wayland() || std::env::var("GDK_BACKEND").as_deref() == Ok("x11") {
        let _ = comp.set_position(PhysicalPosition::new(x as i32, y as i32));
    } else if is_gnome_wayland() {
        notify_gnome_companion_position(x as i32, y as i32);
    }
}

fn notify_gnome_activate_main() {
    if !is_gnome_wayland() {
        return;
    }
    let pid_arg = std::process::id().to_string();
    std::thread::spawn(move || {
        let call_once = || {
            for (path, iface) in [
                (GNOME_TRACKER_PATH, GNOME_TRACKER_IFACE),
                (LEGACY_TRACKER_PATH, LEGACY_TRACKER_IFACE),
            ] {
                let method = format!("{iface}.ActivateMainWindow");
                if let Ok(out) = Command::new("gdbus")
                    .args([
                        "call",
                        "--session",
                        "--dest",
                        GNOME_TRACKER_DEST,
                        "--object-path",
                        path,
                        "--method",
                        &method,
                        &pid_arg,
                    ])
                    .stderr(Stdio::null())
                    .output()
                {
                    if out.status.success() {
                        return String::from_utf8_lossy(&out.stdout).contains("true");
                    }
                }
            }
            false
        };
        if !call_once() {
            std::thread::sleep(Duration::from_millis(45));
            let _ = call_once();
        }
    });
}

pub fn show_and_focus_main_window(
    app: &AppHandle,
    main: &WebviewWindow,
    hide_floating_after: bool,
) {
    if !is_wayland() {
        if hide_floating_after {
            if let Some(comp) = app.get_webview_window("companion") {
                if comp.is_visible().unwrap_or(false) {
                    let _ = comp.hide();
                }
            }
        }
        let _ = main.set_always_on_top(false);
        if main.is_minimized().unwrap_or(false) {
            let _ = main.unminimize();
        }
        if !main.is_visible().unwrap_or(false) {
            let _ = main.show();
        }
        let _ = main.set_focus();
        return;
    }

    // On Wayland, keep "companion" visible & focused until "main" maps/focuses
    // so GTK3 has an active Wayland surface + click serial for xdg_activation_v1.
    let _ = main.set_always_on_top(false);
    if main.is_minimized().unwrap_or(false) {
        let _ = main.unminimize();
    }
    if !main.is_visible().unwrap_or(false) {
        let _ = main.show();
    }
    let _ = main.set_focus();
    if let Ok(gtk_win) = main.gtk_window() {
        gtk_win.present();
    }
    if let Some(display) = gdk::Display::default() {
        display.flush();
    }
    notify_gnome_activate_main();

    let app_retry = app.clone();
    gtk::glib::timeout_add_local_once(Duration::from_millis(35), move || {
        let is_main_active = app_retry
            .try_state::<AppState>()
            .map(|s| s.window_controller.state() == AppWindowState::MainActive)
            .unwrap_or(false);
        if !is_main_active {
            return;
        }
        if let Some(w) = app_retry.get_webview_window("main") {
            if w.is_visible().unwrap_or(false) && !w.is_focused().unwrap_or(false) {
                if let Ok(gtk_win) = w.gtk_window() {
                    gtk_win.present();
                }
                let _ = w.set_focus();
                if let Some(display) = gdk::Display::default() {
                    display.flush();
                }
            }
        }
    });

    if hide_floating_after {
        let app_hide = app.clone();
        gtk::glib::timeout_add_local_once(Duration::from_millis(220), move || {
            let is_main_active = app_hide
                .try_state::<AppState>()
                .map(|s| s.window_controller.state() == AppWindowState::MainActive)
                .unwrap_or(false);
            if !is_main_active {
                return;
            }
            if let Some(comp) = app_hide.get_webview_window("companion") {
                if comp.is_visible().unwrap_or(false) {
                    capture_floating_position(&app_hide, &comp);
                    let _ = comp.hide();
                }
            }
        });
    }
}

pub fn install_main_window_hooks(app: &AppHandle, main_win: &WebviewWindow) {
    if let Ok(gtk_win) = main_win.gtk_window() {
        let app_state = app.clone();
        gtk_win.connect_window_state_event(move |_, event| {
            let changed = event.changed_mask();
            let new_state = event.new_window_state();

            // Only react strictly to ICONIFIED state transitions, never focus loss.
            if changed.contains(WindowState::ICONIFIED) {
                if let Some(state) = app_state.try_state::<AppState>() {
                    let input = if new_state.contains(WindowState::ICONIFIED) {
                        WindowInput::MainMinimizedNative
                    } else {
                        WindowInput::MainRestoredNative
                    };
                    state.window_controller.dispatch(&app_state, input);
                }
            }
            glib::Propagation::Proceed
        });

        let app_map = app.clone();
        gtk_win.connect_map(move |_| {
            if let Some(state) = app_map.try_state::<AppState>() {
                if let Some(w) = app_map.get_webview_window("main") {
                    if !w.is_minimized().unwrap_or(false) {
                        state
                            .window_controller
                            .dispatch(&app_map, WindowInput::MainShownNative);
                    }
                }
            }
        });

        let app_hide = app.clone();
        gtk_win.connect_hide(move |_| {
            if let Some(state) = app_hide.try_state::<AppState>() {
                state
                    .window_controller
                    .dispatch(&app_hide, WindowInput::MainHiddenNative);
            }
        });
    }

    spawn_gnome_minimize_listener(app.clone());
}

pub fn install_companion_window_hooks(app: &AppHandle, comp: &WebviewWindow) {
    sync_companion_title_for_gnome_tracker(comp);
    if !is_gnome_wayland() {
        return;
    }
    if let Ok(gtk_win) = comp.gtk_window() {
        let app_map = app.clone();
        gtk_win.connect_map(move |_| {
            let always_on_top = app_map
                .try_state::<AppState>()
                .map(|s| s.window_state.lock().unwrap().always_on_top)
                .unwrap_or(true);
            if let Some(w) = app_map.get_webview_window("companion") {
                sync_companion_title_for_gnome_tracker(&w);
                restore_floating_position(&app_map, &w);
            }
            notify_gnome_companion_above_with_force(always_on_top, true);
        });
    }
}

pub fn show_floating_window(
    app: &AppHandle,
    comp: &WebviewWindow,
    always_on_top: bool,
    focus: bool,
) {
    sync_companion_title_for_gnome_tracker(comp);
    restore_floating_position(app, comp);
    if !comp.is_visible().unwrap_or(false) {
        if comp.is_minimized().unwrap_or(false) {
            let _ = comp.unminimize();
        }
        let _ = comp.show();
    }
    apply_floating_always_on_top(app, comp, always_on_top);
    if is_gnome_wayland() {
        let app_post = app.clone();
        gtk::glib::timeout_add_local_once(Duration::from_millis(300), move || {
            let desired = app_post
                .try_state::<AppState>()
                .map(|s| s.window_state.lock().unwrap().always_on_top)
                .unwrap_or(always_on_top);
            if let Some(w) = app_post.get_webview_window("companion") {
                if w.is_visible().unwrap_or(false) {
                    sync_companion_title_for_gnome_tracker(&w);
                    restore_floating_position(&app_post, &w);
                    notify_gnome_companion_above_with_force(desired, true);
                }
            }
        });
    }
    if focus {
        let _ = comp.set_focus();
    }
}

pub fn apply_floating_always_on_top(
    _app: &AppHandle,
    comp: &WebviewWindow,
    always_on_top: bool,
) {
    sync_companion_title_for_gnome_tracker(comp);
    let _ = comp.set_always_on_top(always_on_top);
    let _ = comp.set_visible_on_all_workspaces(always_on_top);
    if comp.is_visible().unwrap_or(false) {
        notify_gnome_companion_above(always_on_top);
    }
}

#[cfg(test)]
mod tests {
    use super::{parse_companion_geometry_json, parse_minimized_signal};

    #[test]
    fn parses_gnome_minimize_dbus_monitor_line() {
        let line = "/org/gnome/Shell/Extensions/PacteusWindowTracker: org.gnome.Shell.Extensions.PacteusWindowTracker.MainWindowMinimizedChanged (uint32 4242, true)";
        assert_eq!(parse_minimized_signal(line, 4242), Some(true));
        assert_eq!(parse_minimized_signal(line, 9999), None);

        let restore_line = "/org/gnome/Shell/Extensions/PacteusWindowTracker: org.gnome.Shell.Extensions.PacteusWindowTracker.MainWindowMinimizedChanged (uint32 4242, false)";
        assert_eq!(parse_minimized_signal(restore_line, 4242), Some(false));
    }

    #[test]
    fn parses_gnome_companion_geometry_gvariant() {
        let raw = r#"('{"x": 1412, "y": 640, "width": 500, "height": 400}',)"#;
        assert_eq!(parse_companion_geometry_json(raw), Some((1412.0, 640.0)));
        assert_eq!(parse_companion_geometry_json("('{}',)"), None);
    }
}

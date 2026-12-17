#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "windows")]
mod windows;

use tauri::{AppHandle, WebviewWindow};

pub fn install_companion_window_hooks(app: &AppHandle, comp: &WebviewWindow) {
    #[cfg(target_os = "linux")]
    linux::install_companion_window_hooks(app, comp);

    #[cfg(not(target_os = "linux"))]
    {
        let _ = (app, comp);
    }
}

pub fn install_main_window_hooks(app: &AppHandle, main_win: &WebviewWindow) {
    #[cfg(target_os = "windows")]
    windows::install_main_window_hooks(app, main_win);

    #[cfg(target_os = "linux")]
    linux::install_main_window_hooks(app, main_win);

    #[cfg(not(any(target_os = "windows", target_os = "linux")))]
    {
        let _ = (app, main_win);
    }
}

pub fn show_floating_window(
    app: &AppHandle,
    comp: &WebviewWindow,
    always_on_top: bool,
    focus: bool,
) {
    #[cfg(target_os = "windows")]
    windows::show_floating_window(app, comp, always_on_top, focus);

    #[cfg(target_os = "linux")]
    linux::show_floating_window(app, comp, always_on_top, focus);

    #[cfg(not(any(target_os = "windows", target_os = "linux")))]
    {
        let _ = app;
        if !comp.is_visible().unwrap_or(false) {
            let _ = comp.unminimize();
            let _ = comp.show();
        }
        let _ = comp.set_always_on_top(always_on_top);
        if focus {
            let _ = comp.set_focus();
        }
    }
}

pub fn show_and_focus_main_window(
    app: &AppHandle,
    main: &WebviewWindow,
    hide_floating_after: bool,
) {
    #[cfg(target_os = "linux")]
    linux::show_and_focus_main_window(app, main, hide_floating_after);

    #[cfg(not(target_os = "linux"))]
    {
        use tauri::Manager;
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
    }
}

pub fn capture_floating_position(app: &AppHandle, comp: &WebviewWindow) {
    #[cfg(target_os = "linux")]
    linux::capture_floating_position(app, comp);

    #[cfg(not(target_os = "linux"))]
    {
        use crate::AppState;
        use pacteus_core::state::save_window_state;
        use std::sync::atomic::Ordering;
        use std::sync::Arc;
        use tauri::Manager;
        if let (Ok(pos), Some(state)) = (comp.outer_position(), app.try_state::<AppState>()) {
            let (snapshot, state_file, my_gen, gen_ref) = {
                let mut ws = state.window_state.lock().unwrap();
                ws.x = Some(pos.x as f64);
                ws.y = Some(pos.y as f64);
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
    }
}

pub fn schedule_capture_floating_position(app: &AppHandle) {
    #[cfg(target_os = "linux")]
    linux::schedule_capture_floating_position(app);

    #[cfg(not(target_os = "linux"))]
    {
        use tauri::Manager;
        if let Some(comp) = app.get_webview_window("companion") {
            capture_floating_position(app, &comp);
        }
    }
}

pub fn apply_floating_always_on_top(
    app: &AppHandle,
    comp: &WebviewWindow,
    always_on_top: bool,
) {
    #[cfg(target_os = "windows")]
    windows::apply_floating_always_on_top(app, comp, always_on_top);

    #[cfg(target_os = "linux")]
    linux::apply_floating_always_on_top(app, comp, always_on_top);

    #[cfg(not(any(target_os = "windows", target_os = "linux")))]
    {
        let _ = app;
        let _ = comp.set_always_on_top(always_on_top);
    }
}

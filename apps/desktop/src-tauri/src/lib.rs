mod platform;
mod tray_animator;
mod window_controller;

use pacteus_core::capabilities::{detect_current, CapabilityStatus, DesktopCapabilities};
use pacteus_core::state::{
    clamp_state_to_displays, load_window_state, save_window_state, AppWindowState,
    CompanionWindowState, DisplayRect, WindowInput,
};
use serde::Serialize;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, LogicalSize, Manager, PhysicalPosition, State, WindowEvent};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
use tauri_plugin_notification::NotificationExt;
use tray_animator::TrayAnimator;
use window_controller::WindowController;

const GLOBAL_SHORTCUT: &str = "CommandOrControl+Shift+Space";
const DEFAULT_API_URL: &str = "http://127.0.0.1:18420";

pub(crate) struct AppState {
    api_base: String,
    state_file: PathBuf,
    capabilities: DesktopCapabilities,
    pub(crate) window_state: Mutex<CompanionWindowState>,
    pub(crate) window_controller: WindowController,
    pub(crate) persist_gen: Arc<AtomicU64>,
    pub(crate) tray_animator: TrayAnimator,
}

#[derive(Serialize)]
struct DesktopConfig {
    api_base: String,
    shortcut: String,
}

#[tauri::command]
fn get_capabilities(state: State<'_, AppState>) -> DesktopCapabilities {
    state.capabilities.clone()
}

#[tauri::command]
fn get_config(state: State<'_, AppState>) -> DesktopConfig {
    DesktopConfig {
        api_base: state.api_base.clone(),
        shortcut: GLOBAL_SHORTCUT.to_string(),
    }
}

#[tauri::command]
fn get_window_state(state: State<'_, AppState>) -> AppWindowState {
    state.window_controller.state()
}

#[derive(Serialize)]
struct MaxSizeDto {
    max_width: f64,
    max_height: f64,
}

#[tauri::command]
fn get_companion_always_on_top(state: State<'_, AppState>) -> bool {
    state.window_state.lock().unwrap().always_on_top
}

#[tauri::command]
fn get_companion_max_size(state: State<'_, AppState>) -> MaxSizeDto {
    let ws = state.window_state.lock().unwrap();
    MaxSizeDto {
        max_width: ws.max_width,
        max_height: ws.max_height,
    }
}

#[tauri::command]
fn set_companion_max_size(app: AppHandle, max_width: f64, max_height: f64) -> MaxSizeDto {
    let clamped_w = max_width.clamp(340.0, 1600.0);
    let clamped_h = max_height.clamp(380.0, 1400.0);
    let (cur_w, cur_h) = {
        let state = app.state::<AppState>();
        let mut ws = state.window_state.lock().unwrap();
        ws.max_width = clamped_w;
        ws.max_height = clamped_h;
        ws.width = ws.width.clamp(320.0, clamped_w);
        ws.height = ws.height.clamp(360.0, clamped_h);
        let _ = save_window_state(&state.state_file, &ws);
        (ws.width, ws.height)
    };
    if let Some(win) = app.get_webview_window("companion") {
        let _ = win.set_max_size(Some(LogicalSize::new(clamped_w, clamped_h)));
        if let Ok(size) = win.inner_size() {
            let sf = win.scale_factor().unwrap_or(1.0);
            let lw = size.width as f64 / sf;
            let lh = size.height as f64 / sf;
            if lw > clamped_w || lh > clamped_h {
                let _ = win.set_size(LogicalSize::new(lw.min(clamped_w).max(cur_w.min(clamped_w)), lh.min(clamped_h).max(cur_h.min(clamped_h))));
            }
        }
    }
    MaxSizeDto {
        max_width: clamped_w,
        max_height: clamped_h,
    }
}

#[tauri::command]
fn set_companion_always_on_top(app: AppHandle, enabled: bool) -> bool {
    {
        let state = app.state::<AppState>();
        let mut ws = state.window_state.lock().unwrap();
        ws.always_on_top = enabled;
        let _ = save_window_state(&state.state_file, &ws);
    }
    if let Some(win) = app.get_webview_window("companion") {
        platform::apply_floating_always_on_top(&app, &win, enabled);
    }
    enabled
}

#[tauri::command]
fn open_full_app(app: AppHandle) -> Result<(), String> {
    if app.get_webview_window("main").is_some() {
        app.state::<AppState>()
            .window_controller
            .dispatch(&app, WindowInput::OpenMain);
        Ok(())
    } else {
        Err("Main Pacteus window not found".into())
    }
}

#[tauri::command]
fn open_dashboard(app: AppHandle) -> Result<(), String> {
    open_full_app(app)
}

#[tauri::command]
fn minimize_to_floating(app: AppHandle) {
    app.state::<AppState>()
        .window_controller
        .dispatch(&app, WindowInput::HideMainToFloating);
}

#[tauri::command]
fn hide_to_tray(app: AppHandle) {
    app.state::<AppState>()
        .window_controller
        .dispatch(&app, WindowInput::HideFloatingToTray);
}

#[tauri::command]
fn notify_native(app: AppHandle, title: String, body: String) -> Result<(), String> {
    app.notification()
        .builder()
        .title(title)
        .body(body)
        .show()
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn set_tray_mascot_state(app: AppHandle, state: String) {
    app.state::<AppState>()
        .tray_animator
        .set_state(&app, &state);
}

fn patch_backend_settings(api_base: String, payload: serde_json::Value) {
    tauri::async_runtime::spawn(async move {
        let client = reqwest::Client::new();
        let _ = client
            .patch(format!("{api_base}/api/v1/settings"))
            .json(&payload)
            .send()
            .await;
    });
}

fn persist_companion_bounds(app: &AppHandle) {
    let Some(win) = app.get_webview_window("companion") else {
        return;
    };
    let state = app.state::<AppState>();
    let can_read_native_pos = state.capabilities.absolute_window_placement.status
        != CapabilityStatus::Unsupported
        || std::env::var("GDK_BACKEND").as_deref() == Ok("x11");
    let (snapshot, state_file, my_gen, gen_ref) = {
        let mut ws = state.window_state.lock().unwrap();
        if can_read_native_pos {
            if let Ok(pos) = win.outer_position() {
                ws.x = Some(pos.x as f64);
                ws.y = Some(pos.y as f64);
            }
        }
        if let Ok(size) = win.inner_size() {
            let sf = win.scale_factor().unwrap_or(1.0);
            ws.width = (size.width as f64 / sf).clamp(320.0, ws.max_width);
            ws.height = (size.height as f64 / sf).clamp(360.0, ws.max_height);
        }
        if let Ok(Some(monitor)) = win.current_monitor() {
            ws.display_id = monitor.name().cloned();
        }
        let next_gen = state.persist_gen.fetch_add(1, Ordering::AcqRel) + 1;
        (ws.clone(), state.state_file.clone(), next_gen, Arc::clone(&state.persist_gen))
    };
    tauri::async_runtime::spawn_blocking(move || {
        std::thread::sleep(Duration::from_millis(450));
        if gen_ref.load(Ordering::Acquire) == my_gen {
            let _ = save_window_state(&state_file, &snapshot);
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let capabilities = detect_current();
    let api_base = std::env::var("PACTEUS_API_URL")
        .or_else(|_| std::env::var("PERSONAL_OS_API_URL"))
        .unwrap_or_else(|_| DEFAULT_API_URL.into());
    let open_app_on_start = std::env::args().any(|a| a == "--open-app");
    let cfg_root = dirs::config_dir().unwrap_or_else(|| PathBuf::from("."));
    let state_file = cfg_root.join("pacteus").join("tauri-companion-state.json");
    let legacy_state_file = cfg_root.join("personal-os").join("tauri-companion-state.json");
    let initial_state = if state_file.exists() || !legacy_state_file.exists() {
        load_window_state(&state_file)
    } else {
        let migrated = load_window_state(&legacy_state_file);
        let _ = save_window_state(&state_file, &migrated);
        migrated
    };

    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, _shortcut, event| {
                    if event.state == ShortcutState::Pressed {
                        app.state::<AppState>()
                            .window_controller
                            .dispatch(app, WindowInput::SummonFloating);
                    }
                })
                .build(),
        )
        .manage(AppState {
            api_base: api_base.clone(),
            state_file,
            capabilities: capabilities.clone(),
            window_state: Mutex::new(initial_state),
            window_controller: WindowController::new(open_app_on_start),
            persist_gen: Arc::new(AtomicU64::new(0)),
            tray_animator: TrayAnimator::new(),
        })
        .invoke_handler(tauri::generate_handler![
            get_capabilities,
            get_config,
            get_window_state,
            get_companion_always_on_top,
            set_companion_always_on_top,
            get_companion_max_size,
            set_companion_max_size,
            open_full_app,
            open_dashboard,
            minimize_to_floating,
            hide_to_tray,
            notify_native,
            set_tray_mascot_state
        ])
        .setup(move |app| {
            let handle = app.handle().clone();

            // Floating Companion window ("companion"): visibility strictly derived from WindowController
            if let Some(win) = app.get_webview_window("companion") {
                if let Some(icon) = app.default_window_icon().cloned() {
                    let _ = win.set_icon(icon);
                }
                let state = app.state::<AppState>();
                let monitors: Vec<DisplayRect> = win
                    .available_monitors()
                    .unwrap_or_default()
                    .into_iter()
                    .enumerate()
                    .map(|(i, m)| DisplayRect {
                        id: m.name().cloned().unwrap_or_else(|| format!("display-{i}")),
                        x: m.position().x as f64,
                        y: m.position().y as f64,
                        width: m.size().width as f64,
                        height: m.size().height as f64,
                    })
                    .collect();

                let mut ws = state.window_state.lock().unwrap();
                *ws = clamp_state_to_displays(&ws, &monitors);
                let _ = win.set_max_size(Some(LogicalSize::new(ws.max_width, ws.max_height)));
                let _ = win.set_size(LogicalSize::new(
                    ws.width.clamp(320.0, ws.max_width),
                    ws.height.clamp(360.0, ws.max_height),
                ));
                if let (Some(x), Some(y)) = (ws.x, ws.y) {
                    if state.capabilities.absolute_window_placement.status
                        != CapabilityStatus::Unsupported
                        || std::env::var("GDK_BACKEND").as_deref() == Ok("x11")
                    {
                        let _ = win.set_position(PhysicalPosition::new(x as i32, y as i32));
                    }
                }
                drop(ws);
                platform::install_companion_window_hooks(&handle, &win);

                let h_close = handle.clone();
                win.on_window_event(move |event| match event {
                    WindowEvent::CloseRequested { api, .. } => {
                        api.prevent_close();
                        h_close
                            .state::<AppState>()
                            .window_controller
                            .dispatch(&h_close, WindowInput::HideFloatingToTray);
                    }
                    WindowEvent::Focused(false) => {
                        platform::schedule_capture_floating_position(&h_close);
                    }
                    WindowEvent::Moved(_) | WindowEvent::Resized(_) => {
                        persist_companion_bounds(&h_close);
                    }
                    _ => {}
                });
            }

            // Full native desktop window ("main"): OS-native lifecycle hooks + strict mutual exclusion
            if let Some(main_win) = app.get_webview_window("main") {
                if let Some(icon) = app.default_window_icon().cloned() {
                    let _ = main_win.set_icon(icon);
                }
                let _ = main_win.set_always_on_top(false);
                platform::install_main_window_hooks(&handle, &main_win);

                let h_main = handle.clone();
                main_win.on_window_event(move |event| match event {
                    WindowEvent::CloseRequested { api, .. } => {
                        api.prevent_close();
                        h_main
                            .state::<AppState>()
                            .window_controller
                            .dispatch(&h_main, WindowInput::MainCloseRequested);
                    }
                    // One-way restore guard: if a Wayland compositor unminimizes/activates Main
                    // from dock/overview without sending GDK ICONIFIED, reconcile cleanly.
                    WindowEvent::Focused(true) => {
                        if let Some(w) = h_main.get_webview_window("main") {
                            if !w.is_minimized().unwrap_or(false) && w.is_visible().unwrap_or(false)
                            {
                                let state = h_main.state::<AppState>();
                                state
                                    .window_controller
                                    .dispatch(&h_main, WindowInput::MainFocusedNative);
                                if state.window_controller.state() == AppWindowState::MainActive {
                                    if let Some(comp) = h_main.get_webview_window("companion") {
                                        if comp.is_visible().unwrap_or(false) {
                                            let _ = comp.hide();
                                        }
                                    }
                                }
                            }
                        }
                    }
                    // Losing keyboard focus (Alt+Tab, clicking another app) NEVER opens Floating.
                    WindowEvent::Focused(false) => {}
                    _ => {}
                });
            }

            app.state::<AppState>()
                .window_controller
                .initialize_windows(&handle);

            if capabilities.global_shortcut.status == CapabilityStatus::Supported {
                let _ = app.global_shortcut().register(GLOBAL_SHORTCUT);
            }

            let open_item = MenuItemBuilder::with_id("open_app", "Open Pacteus").build(app)?;
            let toggle_item =
                MenuItemBuilder::with_id("toggle", "Show / Hide Floating Chat").build(app)?;
            let pause_item =
                MenuItemBuilder::with_id("pause_mon", "Toggle Pause Monitoring").build(app)?;
            let emergency_item = MenuItemBuilder::with_id(
                "emergency",
                "Enable Emergency Override",
            )
            .build(app)?;
            let quit_item =
                MenuItemBuilder::with_id("quit", "Quit Pacteus").build(app)?;

            let menu = MenuBuilder::new(app)
                .item(&open_item)
                .item(&toggle_item)
                .separator()
                .item(&pause_item)
                .item(&emergency_item)
                .separator()
                .item(&quit_item)
                .build()?;

            let api_for_tray = api_base.clone();
            let mut tray_builder = TrayIconBuilder::with_id(tray_animator::TRAY_ID)
                .menu(&menu)
                .tooltip("Pacteus")
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        let app = tray.app_handle();
                        app.state::<AppState>()
                            .window_controller
                            .dispatch(app, WindowInput::OpenMain);
                    }
                })
                .on_menu_event(move |app, event| match event.id().as_ref() {
                    "open_app" => {
                        app.state::<AppState>()
                            .window_controller
                            .dispatch(app, WindowInput::OpenMain);
                    }
                    "toggle" => {
                        app.state::<AppState>()
                            .window_controller
                            .dispatch(app, WindowInput::ToggleFloating);
                    }
                    "pause_mon" => {
                        patch_backend_settings(
                            api_for_tray.clone(),
                            serde_json::json!({"monitoring_paused": true}),
                        );
                    }
                    "emergency" => {
                        patch_backend_settings(
                            api_for_tray.clone(),
                            serde_json::json!({"emergency_override": true}),
                        );
                    }
                    "quit" => {
                        app.exit(0);
                    }
                    _ => {}
                });

            let tray_icon = app.state::<AppState>().tray_animator.initial_icon();
            tray_builder = tray_builder.icon(tray_icon);
            let _ = tray_builder.build(app)?;
            app.state::<AppState>().tray_animator.start(handle.clone());

            let api_startup = api_base.clone();
            let h_startup = handle.clone();
            tauri::async_runtime::spawn(async move {
                let client = reqwest::Client::builder()
                    .timeout(Duration::from_secs(5))
                    .build()
                    .unwrap_or_else(|_| reqwest::Client::new());
                if let Ok(resp) = client.get(format!("{api_startup}/api/v1/settings")).send().await {
                    if let Ok(json) = resp.json::<serde_json::Value>().await {
                        if let (Some(mw), Some(mh)) = (
                            json.get("floating_max_width").and_then(|v| v.as_f64()),
                            json.get("floating_max_height").and_then(|v| v.as_f64()),
                        ) {
                            let h_ui = h_startup.clone();
                            let _ = h_startup.run_on_main_thread(move || {
                                set_companion_max_size(h_ui, mw, mh);
                            });
                        }
                    }
                }
                if let Ok(resp) = client.get(format!("{api_startup}/api/v1/companion/state")).send().await {
                    if let Ok(json) = resp.json::<serde_json::Value>().await {
                        if let Some(st) = json.get("mascot_state").and_then(|v| v.as_str()) {
                            let owned = st.to_string();
                            let h_tray = h_startup.clone();
                            h_startup.state::<AppState>().tray_animator.set_state(&h_tray, &owned);
                        }
                    }
                }
            });

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running Pacteus Tauri 2 application");
}

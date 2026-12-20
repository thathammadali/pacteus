pub mod assist;
mod collector_agent;
mod input;
pub mod overlay;
mod screen_capture;
mod platform;
mod server_config;
pub mod speech;
pub mod voice;
mod tray_animator;
mod window_controller;

use pacteus_core::capabilities::{detect_current, CapabilityStatus, DesktopCapabilities};
use pacteus_core::state::{
    clamp_state_to_displays, load_window_state, save_window_state, AppWindowState,
    CompanionWindowState, DisplayRect, WindowInput,
};
use serde::Serialize;
use server_config::ServerConfig;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::Duration;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, LogicalSize, Manager, PhysicalPosition, State, WindowEvent};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
use tauri_plugin_notification::NotificationExt;
use tray_animator::TrayAnimator;
use window_controller::WindowController;

const GLOBAL_SHORTCUT: &str = "CommandOrControl+Shift+Space";

pub(crate) struct AppState {
    /// The Pacteus server this client talks to (URL + API token). Changed from the in-app Server dialog.
    server: RwLock<ServerConfig>,
    server_file: PathBuf,
    server_tx: tokio::sync::watch::Sender<ServerConfig>,
    agent: Arc<collector_agent::Shared>,
    state_file: PathBuf,
    capabilities: DesktopCapabilities,
    pub(crate) window_state: Mutex<CompanionWindowState>,
    pub(crate) window_controller: WindowController,
    pub(crate) persist_gen: Arc<AtomicU64>,
    pub(crate) tray_animator: TrayAnimator,
    pub(crate) voice: voice::VoiceController,
    voice_file: PathBuf,
    pub(crate) speaker: speech::Speaker,
    pub(crate) assist: assist::AssistController,
    assist_file: PathBuf,
}

#[derive(Serialize)]
struct DesktopConfig {
    api_base: String,
    token: Option<String>,
    shortcut: String,
}

fn desktop_config(cfg: &ServerConfig) -> DesktopConfig {
    DesktopConfig {
        api_base: cfg.api_base.clone(),
        token: cfg.token.clone(),
        shortcut: GLOBAL_SHORTCUT.to_string(),
    }
}

pub(crate) fn current_server(app: &AppHandle) -> ServerConfig {
    app.state::<AppState>().server.read().unwrap().clone()
}

#[tauri::command]
fn get_capabilities(state: State<'_, AppState>) -> DesktopCapabilities {
    state.capabilities.clone()
}

#[tauri::command]
fn get_config(state: State<'_, AppState>) -> DesktopConfig {
    desktop_config(&state.server.read().unwrap())
}

/// Persists the server URL/token (token file is user-only readable) and restarts the collector agent.
#[tauri::command]
fn set_server_config(
    state: State<'_, AppState>,
    api_base: String,
    token: Option<String>,
) -> Result<DesktopConfig, String> {
    let cfg = ServerConfig {
        api_base: server_config::normalize_base(&api_base),
        token: token.map(|t| t.trim().to_string()).filter(|t| !t.is_empty()),
    };
    if cfg.api_base.is_empty() {
        return Err("Server URL is required".into());
    }
    server_config::save(&state.server_file, &cfg).map_err(|e| format!("Could not save server settings: {e}"))?;
    *state.server.write().unwrap() = cfg.clone();
    let _ = state.server_tx.send(cfg.clone());
    Ok(desktop_config(&cfg))
}

/// Pushes ActivityWatch / Screenpipe data to the server right now and reports what happened.
#[tauri::command]
async fn sync_collectors_now(state: State<'_, AppState>) -> Result<String, String> {
    let agent = Arc::clone(&state.agent);
    Ok(collector_agent::sync_now(&agent).await)
}

#[tauri::command]
fn get_collector_status(state: State<'_, AppState>) -> collector_agent::AgentStatus {
    state.agent.snapshot()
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

/// Called by the floating companion page whenever its content height changes. The window is transparent, so any
/// window area beyond the content is an invisible box that blocks clicks and stops the mascot reaching the screen
/// edges; keep the window exactly as tall as what is drawn. The top edge stays put so the mascot never jumps.
#[tauri::command]
fn fit_companion_height(app: AppHandle, height: f64) {
    let Some(win) = app.get_webview_window("companion") else { return };
    let max_h = app.state::<AppState>().window_state.lock().unwrap().max_height;
    let new_h = height.clamp(96.0, max_h.max(96.0));
    let sf = win.scale_factor().unwrap_or(1.0);
    let Ok(size) = win.inner_size() else { return };
    let cur_h = size.height as f64 / sf;
    if (cur_h - new_h).abs() < 1.5 {
        return;
    }
    let cur_w = size.width as f64 / sf;
    let _ = win.set_size(LogicalSize::new(cur_w, new_h));
}

#[derive(Serialize)]
struct VoiceSettingsDto {
    enabled: bool,
    hotkey: String,
    phase: voice::Phase,
    speaking: bool,
    /// Is a system-wide hotkey possible in this session? (Not on native Wayland: use the trigger command instead.)
    global_hotkey_supported: bool,
    hotkey_error: Option<String>,
    /// Command to bind to any key in the desktop's own keyboard settings.
    trigger_command: String,
    default_hotkey: String,
    /// Chosen microphone and speakers ("" = system default).
    input_device: String,
    output_device: String,
}

fn voice_settings_dto(app: &AppHandle) -> VoiceSettingsDto {
    let state = app.state::<AppState>();
    let s = state.voice.settings.lock().unwrap().clone();
    let hotkey_error = state.voice.hotkey_error.lock().unwrap().clone();
    VoiceSettingsDto {
        enabled: s.enabled,
        hotkey: s.hotkey,
        phase: state.voice.phase(),
        speaking: state.speaker.is_speaking(),
        global_hotkey_supported: state.capabilities.global_shortcut.status == CapabilityStatus::Supported,
        hotkey_error,
        trigger_command: "pacteus --voice-toggle".to_string(),
        default_hotkey: voice::DEFAULT_HOTKEY.to_string(),
        input_device: s.input_device,
        output_device: s.output_device,
    }
}

/// (Re)register the voice hotkey; the previous one is released first. Errors are kept for the Settings screen.
fn apply_voice_hotkey(app: &AppHandle) {
    let state = app.state::<AppState>();
    let settings = state.voice.settings.lock().unwrap().clone();
    let gs = app.global_shortcut();
    state.voice.hotkey_id.store(0, Ordering::SeqCst);
    if let Some(old) = state.voice.registered.lock().unwrap().take() {
        let _ = gs.unregister(old);
    }
    *state.voice.hotkey_error.lock().unwrap() = None;
    if !settings.enabled {
        return;
    }
    if state.capabilities.global_shortcut.status == CapabilityStatus::Unsupported {
        return;
    }
    match settings.hotkey.parse::<tauri_plugin_global_shortcut::Shortcut>() {
        Err(_) => {
            *state.voice.hotkey_error.lock().unwrap() =
                Some(format!("'{}' is not a valid shortcut. Example: Ctrl+Alt+Space", settings.hotkey));
        }
        Ok(sc) => match gs.register(sc) {
            Ok(()) => {
                state.voice.hotkey_id.store(sc.id(), Ordering::SeqCst);
                *state.voice.registered.lock().unwrap() = Some(sc);
            }
            Err(e) => {
                *state.voice.hotkey_error.lock().unwrap() =
                    Some(format!("Could not register {}: {e}. Another app may be using it.", settings.hotkey));
            }
        },
    }
}

#[tauri::command]
fn get_voice_settings(app: AppHandle) -> VoiceSettingsDto {
    voice_settings_dto(&app)
}

#[tauri::command]
fn set_voice_settings(app: AppHandle, enabled: bool, hotkey: String) -> Result<VoiceSettingsDto, String> {
    let hotkey = hotkey.trim().to_string();
    if hotkey.parse::<tauri_plugin_global_shortcut::Shortcut>().is_err() {
        return Err(format!("'{hotkey}' is not a valid shortcut. Example: Ctrl+Alt+Space"));
    }
    {
        let state = app.state::<AppState>();
        let old = state.voice.settings.lock().unwrap().clone();
        let new = voice::VoiceSettings { enabled, hotkey, ..old };
        voice::save_settings(&state.voice_file, &new).map_err(|e| e.to_string())?;
        *state.voice.settings.lock().unwrap() = new;
    }
    apply_voice_hotkey(&app);
    Ok(voice_settings_dto(&app))
}

/// Microphones and speakers on this computer (the Voice settings dropdowns).
#[tauri::command]
async fn list_audio_devices() -> voice::AudioDevices {
    tauri::async_runtime::spawn_blocking(voice::list_audio_devices).await.unwrap_or_default()
}

/// Choose the microphone and the speakers ("" = follow the system default).
#[tauri::command]
fn set_audio_devices(app: AppHandle, input_device: String, output_device: String) -> Result<VoiceSettingsDto, String> {
    {
        let state = app.state::<AppState>();
        let mut new = state.voice.settings.lock().unwrap().clone();
        new.input_device = input_device.trim().to_string();
        new.output_device = output_device.trim().to_string();
        voice::save_settings(&state.voice_file, &new).map_err(|e| e.to_string())?;
        *state.voice.settings.lock().unwrap() = new;
    }
    Ok(voice_settings_dto(&app))
}

#[derive(Serialize)]
struct AssistSettingsDto {
    enabled: bool,
    hotkey: String,
    input: String,
    phase: assist::Phase,
    global_hotkey_supported: bool,
    hotkey_error: Option<String>,
    trigger_command: String,
    default_hotkey: String,
}

fn assist_settings_dto(app: &AppHandle) -> AssistSettingsDto {
    let state = app.state::<AppState>();
    let s = state.assist.settings.lock().unwrap().clone();
    let hotkey_error = state.assist.hotkey_error.lock().unwrap().clone();
    AssistSettingsDto {
        enabled: s.enabled,
        hotkey: s.hotkey,
        input: s.input,
        phase: state.assist.phase(),
        global_hotkey_supported: state.capabilities.global_shortcut.status == CapabilityStatus::Supported,
        hotkey_error,
        trigger_command: "pacteus --assist-toggle".to_string(),
        default_hotkey: assist::DEFAULT_HOTKEY.to_string(),
    }
}

/// (Re)register the screen-assistant hotkey; the previous one is released first.
fn apply_assist_hotkey(app: &AppHandle) {
    let state = app.state::<AppState>();
    let settings = state.assist.settings.lock().unwrap().clone();
    let gs = app.global_shortcut();
    state.assist.hotkey_id.store(0, Ordering::SeqCst);
    if let Some(old) = state.assist.registered.lock().unwrap().take() {
        let _ = gs.unregister(old);
    }
    *state.assist.hotkey_error.lock().unwrap() = None;
    if !settings.enabled || state.capabilities.global_shortcut.status == CapabilityStatus::Unsupported {
        return;
    }
    match settings.hotkey.parse::<tauri_plugin_global_shortcut::Shortcut>() {
        Err(_) => {
            *state.assist.hotkey_error.lock().unwrap() =
                Some(format!("'{}' is not a valid shortcut. Example: Ctrl+Alt+A", settings.hotkey));
        }
        Ok(sc) => match gs.register(sc) {
            Ok(()) => {
                state.assist.hotkey_id.store(sc.id(), Ordering::SeqCst);
                *state.assist.registered.lock().unwrap() = Some(sc);
            }
            Err(e) => {
                *state.assist.hotkey_error.lock().unwrap() =
                    Some(format!("Could not register {}: {e}. Another app may be using it.", settings.hotkey));
            }
        },
    }
}

#[tauri::command]
fn get_assist_settings(app: AppHandle) -> AssistSettingsDto {
    assist_settings_dto(&app)
}

#[tauri::command]
fn set_assist_settings(app: AppHandle, enabled: bool, hotkey: String, input: String) -> Result<AssistSettingsDto, String> {
    let hotkey = hotkey.trim().to_string();
    if hotkey.parse::<tauri_plugin_global_shortcut::Shortcut>().is_err() {
        return Err(format!("'{hotkey}' is not a valid shortcut. Example: Ctrl+Alt+A"));
    }
    if !["auto", "portal", "xdotool", "ydotool"].contains(&input.as_str()) {
        return Err("Input method must be auto, portal, xdotool or ydotool.".into());
    }
    {
        let state = app.state::<AppState>();
        let new = assist::AssistSettings { enabled, hotkey, input };
        assist::save_settings(&state.assist_file, &new).map_err(|e| e.to_string())?;
        *state.assist.settings.lock().unwrap() = new;
    }
    apply_assist_hotkey(&app);
    Ok(assist_settings_dto(&app))
}

#[tauri::command]
async fn assist_status(app: AppHandle) -> assist::StatusDto {
    assist::status(&app).await
}

#[tauri::command]
async fn assist_grant_control(app: AppHandle) -> Result<String, String> {
    assist::grant_control(&app).await
}

#[tauri::command]
fn assist_forget_approval() {
    assist::forget_approval();
}

#[tauri::command]
fn assist_toggle(app: AppHandle) {
    assist::toggle(&app);
}

#[tauri::command]
fn assist_submit(app: AppHandle, text: String) {
    assist::submit(&app, text, false);
}

#[tauri::command]
fn assist_run(app: AppHandle, text: String) {
    assist::run_from_chat(&app, text);
}

#[tauri::command]
fn assist_stop(app: AppHandle) {
    assist::stop(&app);
}

#[tauri::command]
fn assist_exit(app: AppHandle) {
    assist::end_session(&app);
}

#[tauri::command]
fn assist_next(app: AppHandle) {
    assist::next(&app);
}

#[tauri::command]
fn assist_confirm(app: AppHandle, ok: bool) {
    assist::confirm(&app, ok);
}

#[tauri::command]
fn voice_toggle(app: AppHandle) {
    voice::toggle(&app);
}

#[tauri::command]
fn voice_cancel(app: AppHandle) {
    voice::cancel(&app);
}

/// Silence the spoken reply (Esc, or the stop button).
#[tauri::command]
fn voice_stop_speaking(app: AppHandle) {
    speech::stop(&app);
}

/// Speak a reply that arrived by typing. Only done when Settings > Voice > "Speak replies" is "Always"
/// (`force` is for the Settings "Test voice" button). Returns whether anything was spoken.
#[tauri::command]
async fn speak_reply(app: AppHandle, text: String, force: Option<bool>) -> Result<bool, String> {
    if text.trim().is_empty() {
        return Ok(false);
    }
    if !force.unwrap_or(false) && speech::mode(&current_server(&app)).await != "always" {
        return Ok(false);
    }
    if app.state::<AppState>().voice.phase() == voice::Phase::Listening {
        return Ok(false); // never talk over the microphone
    }
    speech::speak(app, text).await.map(|_| true)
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

fn patch_backend_settings(cfg: ServerConfig, payload: serde_json::Value) {
    tauri::async_runtime::spawn(async move {
        let client = reqwest::Client::new();
        let mut req = client.patch(cfg.url("/api/v1/settings")).json(&payload);
        if let Some(auth) = cfg.authorization() {
            req = req.header("Authorization", auth);
        }
        let _ = req.send().await;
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
    let open_app_on_start = std::env::args().any(|a| a == "--open-app");
    let cfg_root = dirs::config_dir().unwrap_or_else(|| PathBuf::from("."));
    let state_file = cfg_root.join("pacteus").join("tauri-companion-state.json");
    let legacy_state_file = cfg_root.join("personal-os").join("tauri-companion-state.json");
    let server_file = server_config::config_path(&cfg_root);
    let voice_file = voice::settings_path(&cfg_root);
    let initial_voice = voice::load_settings(&voice_file);
    let assist_file = assist::settings_path(&cfg_root);
    let initial_assist = assist::load_settings(&assist_file);
    let initial_server = server_config::resolve(&server_file);
    let (server_tx, server_rx) = tokio::sync::watch::channel(initial_server.clone());
    let agent = collector_agent::Shared::new();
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
                .with_handler(|app, shortcut, event| {
                    if event.state == ShortcutState::Pressed {
                        let state = app.state::<AppState>();
                        if shortcut.id() == state.voice.hotkey_id.load(Ordering::SeqCst) {
                            voice::toggle(app);
                        } else if shortcut.id() == state.assist.hotkey_id.load(Ordering::SeqCst) {
                            assist::toggle(app);
                        } else {
                            state.window_controller.dispatch(app, WindowInput::SummonFloating);
                        }
                    }
                })
                .build(),
        )
        .manage(AppState {
            server: RwLock::new(initial_server.clone()),
            server_file,
            server_tx,
            agent: Arc::clone(&agent),
            state_file,
            capabilities: capabilities.clone(),
            window_state: Mutex::new(initial_state),
            window_controller: WindowController::new(open_app_on_start),
            persist_gen: Arc::new(AtomicU64::new(0)),
            tray_animator: TrayAnimator::new(),
            voice: voice::VoiceController::new(initial_voice),
            voice_file,
            speaker: speech::Speaker::default(),
            assist: assist::AssistController::new(initial_assist),
            assist_file,
        })
        .invoke_handler(tauri::generate_handler![
            get_capabilities,
            get_config,
            set_server_config,
            sync_collectors_now,
            get_collector_status,
            get_window_state,
            get_companion_always_on_top,
            set_companion_always_on_top,
            get_companion_max_size,
            set_companion_max_size,
            fit_companion_height,
            get_voice_settings,
            set_voice_settings,
            list_audio_devices,
            set_audio_devices,
            voice_toggle,
            voice_cancel,
            voice_stop_speaking,
            speak_reply,
            get_assist_settings,
            set_assist_settings,
            assist_status,
            assist_grant_control,
            assist_forget_approval,
            assist_toggle,
            assist_submit,
            assist_run,
            assist_stop,
            assist_exit,
            assist_next,
            assist_confirm,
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
                let _ = win.set_min_size(Some(LogicalSize::new(320.0, 96.0)));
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
            apply_voice_hotkey(&handle);
            apply_assist_hotkey(&handle);
            voice::listen_for_triggers(handle.clone());

            let open_item = MenuItemBuilder::with_id("open_app", "Open Pacteus").build(app)?;
            let toggle_item =
                MenuItemBuilder::with_id("toggle", "Show / Hide Floating Chat").build(app)?;
            let voice_item =
                MenuItemBuilder::with_id("voice", "Start / Stop Voice Input").build(app)?;
            let assist_item =
                MenuItemBuilder::with_id("assist", "Screen Assistant").build(app)?;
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
                .item(&voice_item)
                .item(&assist_item)
                .separator()
                .item(&pause_item)
                .item(&emergency_item)
                .separator()
                .item(&quit_item)
                .build()?;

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
                    "voice" => voice::toggle(app),
                    "assist" => assist::toggle(app),
                    "pause_mon" => {
                        patch_backend_settings(
                            current_server(app),
                            serde_json::json!({"monitoring_paused": true}),
                        );
                    }
                    "emergency" => {
                        patch_backend_settings(
                            current_server(app),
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

            // The collector agent streams ActivityWatch / Screenpipe data to the server.
            tauri::async_runtime::spawn(collector_agent::run(server_rx.clone(), Arc::clone(&agent)));

            let startup_cfg = initial_server.clone();
            let h_startup = handle.clone();
            tauri::async_runtime::spawn(async move {
                let client = reqwest::Client::builder()
                    .timeout(Duration::from_secs(5))
                    .build()
                    .unwrap_or_else(|_| reqwest::Client::new());
                let authed = |path: &str| {
                    let mut req = client.get(startup_cfg.url(path));
                    if let Some(auth) = startup_cfg.authorization() {
                        req = req.header("Authorization", auth);
                    }
                    req
                };
                if let Ok(resp) = authed("/api/v1/settings").send().await {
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
                if let Ok(resp) = authed("/api/v1/companion/state").send().await {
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

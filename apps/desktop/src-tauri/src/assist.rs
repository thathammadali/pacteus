//! Screen assistant ("Assistance mode"). A hotkey (or `pacteus --assist-toggle`) opens it; you type or say what you need;
//! Pacteus looks at the screen (Screenpipe), asks the vision model for ONE next step, and either
//!   - points at it with a virtual cursor (and waits until you did it, then looks again), or
//!   - clicks / types it itself, then looks again,
//! until the goal is reached, the step limit is hit, or you press the hotkey again / Esc.
//!
//! Whether Pacteus may act is the server setting "Desktop control" (off / ask / automatic). Even when it may, "teach me
//! how…" requests are answered by pointing. The decision is made on the server (`/api/v1/screen/step`); this module only
//! carries it out, and never acts when the server said "show".
//!
//! Progress goes to every window as the `assist-state` event.

use crate::input::{self, Button, Control};
use crate::overlay::{self, Overlay};
use crate::screen_capture::{self, Frame, Screenpipe};
use crate::AppState;
use base64::Engine as _;
use chrono::{DateTime, Utc};
use pacteus_core::state::{AppWindowState, WindowInput};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicU8, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager};

pub const DEFAULT_HOTKEY: &str = "Ctrl+Alt+A";
const CONFIRM_TIMEOUT: Duration = Duration::from_secs(90);
const USER_STEP_TIMEOUT: Duration = Duration::from_secs(120);
const LINGER: Duration = Duration::from_millis(3500);

// ------------------------------------------------------------------------------------------------ settings file
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct AssistSettings {
    pub enabled: bool,
    pub hotkey: String,
    /// "auto" | "portal" | "xdotool" | "ydotool"
    #[serde(default = "auto")]
    pub input: String,
}

fn auto() -> String {
    "auto".into()
}

impl Default for AssistSettings {
    fn default() -> Self {
        Self { enabled: true, hotkey: DEFAULT_HOTKEY.to_string(), input: auto() }
    }
}

pub fn settings_path(cfg_root: &Path) -> PathBuf {
    cfg_root.join("pacteus").join("assist.json")
}

pub fn load_settings(path: &Path) -> AssistSettings {
    std::fs::read_to_string(path).ok().and_then(|raw| serde_json::from_str(&raw).ok()).unwrap_or_default()
}

pub fn save_settings(path: &Path, s: &AssistSettings) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    std::fs::write(path, serde_json::to_vec_pretty(s).unwrap_or_default())
}

// ------------------------------------------------------------------------------------------------ controller
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Phase {
    Idle,
    /// Waiting for you to type or say what you need.
    Awaiting,
    Working,
}

const PENDING: u8 = 0;
const YES: u8 = 1;
const NO: u8 = 2;

pub struct AssistController {
    phase: Mutex<Phase>,
    cancel: AtomicBool,
    /// Assistant mode: stays on after each task until you switch it off (hotkey, Esc on an idle prompt, or Exit).
    session: AtomicBool,
    next: AtomicBool,
    confirm: AtomicU8,
    run_id: AtomicU64,
    overlay: Mutex<Option<Overlay>>,
    overlay_failed: AtomicBool,
    /// A pointer is on screen and stays there (after "find the …") until you act, ask again, or leave assistant mode.
    pinned: AtomicBool,
    control: tokio::sync::Mutex<Option<Control>>,
    /// The goal Pacteus asked a question about, so the answer continues it.
    pending_goal: Mutex<Option<String>>,
    pub settings: Mutex<AssistSettings>,
    pub hotkey_error: Mutex<Option<String>>,
    pub hotkey_id: AtomicU32,
    pub registered: Mutex<Option<tauri_plugin_global_shortcut::Shortcut>>,
}

impl AssistController {
    pub fn new(settings: AssistSettings) -> Self {
        Self {
            phase: Mutex::new(Phase::Idle),
            cancel: AtomicBool::new(false),
            session: AtomicBool::new(false),
            next: AtomicBool::new(false),
            confirm: AtomicU8::new(PENDING),
            run_id: AtomicU64::new(0),
            overlay: Mutex::new(None),
            overlay_failed: AtomicBool::new(false),
            pinned: AtomicBool::new(false),
            control: tokio::sync::Mutex::new(None),
            pending_goal: Mutex::new(None),
            settings: Mutex::new(settings),
            hotkey_error: Mutex::new(None),
            hotkey_id: AtomicU32::new(0),
            registered: Mutex::new(None),
        }
    }

    pub fn phase(&self) -> Phase {
        *self.phase.lock().unwrap()
    }

    fn set_phase(&self, p: Phase) {
        *self.phase.lock().unwrap() = p;
    }

    fn cancelled(&self) -> bool {
        self.cancel.load(Ordering::SeqCst)
    }
}

fn emit(app: &AppHandle, phase: &str, extra: Value) {
    let mut payload = json!({ "phase": phase });
    if let (Some(o), Some(e)) = (payload.as_object_mut(), extra.as_object()) {
        for (k, v) in e {
            o.insert(k.clone(), v.clone());
        }
    }
    let _ = app.emit("assist-state", payload);
}

fn ctl(app: &AppHandle) -> tauri::State<'_, AppState> {
    app.state::<AppState>()
}

// ------------------------------------------------------------------------------------------------ entry points
/// Hotkey / tray / socket: switch assistant mode on, or off when it is already on.
pub fn toggle(app: &AppHandle) {
    match ctl(app).assist.phase() {
        Phase::Idle => begin(app),
        _ => end_session(app),
    }
}

pub fn begin(app: &AppHandle) {
    let state = ctl(app);
    let a = &state.assist;
    if !a.settings.lock().unwrap().enabled {
        return;
    }
    {
        let mut p = a.phase.lock().unwrap();
        if *p != Phase::Idle {
            return;
        }
        *p = Phase::Awaiting;
    }
    a.session.store(true, Ordering::SeqCst);
    a.cancel.store(false, Ordering::SeqCst);
    a.next.store(false, Ordering::SeqCst);
    a.overlay_failed.store(false, Ordering::SeqCst);
    crate::speech::stop(app);
    if state.window_controller.state() != AppWindowState::MainActive {
        state.window_controller.dispatch(app, WindowInput::SummonFloating);
    }
    let pending = a.pending_goal.lock().unwrap().is_some();
    emit(app, "awaiting", json!({
        "say": if pending { "Go ahead, I'm listening." } else { "Assistant mode is on. What do you need help with on screen? Type it, or press the mic and say it." },
        "session": true,
    }));
}

/// The goal arrives by typing or by voice. A pending question from Pacteus is answered instead of starting over. Said while
/// a task is still running, it replaces that task: the running one is interrupted and the new request starts right after.
pub fn submit(app: &AppHandle, text: String, by_voice: bool) {
    let text = text.trim().to_string();
    if text.is_empty() {
        return;
    }
    let a = &ctl(app).assist;
    match a.phase() {
        Phase::Idle => {}
        Phase::Awaiting => start_run(app, text, by_voice),
        Phase::Working => {
            a.cancel.store(true, Ordering::SeqCst);
            a.confirm.store(NO, Ordering::SeqCst);
            let app = app.clone();
            tauri::async_runtime::spawn(async move {
                for _ in 0..60 {
                    if ctl(&app).assist.phase() == Phase::Awaiting {
                        start_run(&app, text, by_voice);
                        return;
                    }
                    tokio::time::sleep(Duration::from_millis(100)).await;
                }
            });
        }
    }
}

fn start_run(app: &AppHandle, text: String, by_voice: bool) {
    let state = ctl(app);
    let a = &state.assist;
    {
        let mut p = a.phase.lock().unwrap();
        if *p != Phase::Awaiting {
            return;
        }
        *p = Phase::Working;
    }
    a.cancel.store(false, Ordering::SeqCst);
    a.next.store(false, Ordering::SeqCst);
    let goal = match a.pending_goal.lock().unwrap().take() {
        Some(prev) => format!("{prev}\n(The user answered your question: {text})"),
        None => text,
    };
    let id = a.run_id.fetch_add(1, Ordering::SeqCst) + 1;
    let app = app.clone();
    tauri::async_runtime::spawn(async move { run(app, goal, by_voice, id).await });
}

/// Stop (button / Esc): interrupts the task that is running. With nothing running it leaves assistant mode instead.
pub fn stop(app: &AppHandle) {
    let a = &ctl(app).assist;
    match a.phase() {
        Phase::Idle => {}
        Phase::Working => {
            a.cancel.store(true, Ordering::SeqCst);
            a.confirm.store(NO, Ordering::SeqCst);
        }
        Phase::Awaiting => end_session(app),
    }
}

/// Leave assistant mode (hotkey, Exit button): interrupts a running task too.
pub fn end_session(app: &AppHandle) {
    let a = &ctl(app).assist;
    if a.phase() == Phase::Idle {
        return;
    }
    a.session.store(false, Ordering::SeqCst);
    a.cancel.store(true, Ordering::SeqCst);
    a.confirm.store(NO, Ordering::SeqCst);
    if a.phase() == Phase::Awaiting {
        // nothing is running that could clean up
        let app2 = app.clone();
        tauri::async_runtime::spawn(async move { finish(&app2, "stopped", "Assistant mode is off.").await });
    }
}

pub fn next(app: &AppHandle) {
    ctl(app).assist.next.store(true, Ordering::SeqCst);
}

pub fn confirm(app: &AppHandle, ok: bool) {
    ctl(app).assist.confirm.store(if ok { YES } else { NO }, Ordering::SeqCst);
}

/// True in assistant mode (waiting or working): what you say is a request for the assistant, not a chat message.
pub fn wants_voice(app: &AppHandle) -> bool {
    ctl(app).assist.phase() != Phase::Idle
}

// ------------------------------------------------------------------------------------------------ the loop
enum End {
    Done(String),
    Asked(String),
    Stopped,
    Declined,
    Failed(String),
}

async fn run(app: AppHandle, goal: String, by_voice: bool, id: u64) {
    let server = crate::current_server(&app);
    let speak = {
        let mode = crate::speech::mode(&server).await;
        mode == "always" || (mode == "voice" && by_voice)
    };
    let end = drive(&app, &server, &goal, speak, id).await;
    match end {
        End::Done(say) => finish(&app, "done", &say).await,
        End::Asked(q) => {
            *ctl(&app).assist.pending_goal.lock().unwrap() = Some(goal);
            say_aloud(&app, speak, &q);
            // Stay open: the answer continues the same goal.
            ctl(&app).assist.set_phase(Phase::Awaiting);
            emit(&app, "awaiting", json!({ "say": q, "question": true }));
        }
        End::Stopped => finish(&app, "stopped", "Stopped.").await,
        End::Declined => finish(&app, "stopped", "Okay, I stopped without doing that.").await,
        End::Failed(msg) => finish(&app, "error", &msg).await,
    }
}

fn say_aloud(app: &AppHandle, enabled: bool, text: &str) {
    if enabled && !text.trim().is_empty() {
        let app = app.clone();
        let text = text.to_string();
        tauri::async_runtime::spawn(async move {
            let _ = crate::speech::speak(app, text).await;
        });
    }
}

/// A task ended (or the mode was switched off). In assistant mode the result stays on screen and the next request is
/// accepted; otherwise the assistant closes.
async fn finish(app: &AppHandle, phase: &str, say: &str) {
    let state = ctl(app);
    let a = &state.assist;
    a.cancel.store(true, Ordering::SeqCst);
    let keep = a.session.load(Ordering::SeqCst);
    // The pointer at the thing you asked about stays where it is; a caption must not replace it.
    let pin = keep && phase == "done" && a.pinned.load(Ordering::SeqCst);
    if phase != "done" {
        *a.pending_goal.lock().unwrap() = None;
    }
    emit(app, if keep { phase } else { "exited" }, json!({ "say": say }));
    if let Some(c) = a.control.lock().await.take() {
        c.close().await;
    }
    // Leave the last caption up for a moment, then remove the overlay (the process exits, nothing stays in RAM).
    if !pin {
        a.pinned.store(false, Ordering::SeqCst);
        if let Some(ov) = a.overlay.lock().unwrap().as_mut() {
            if keep && !say.is_empty() && phase != "stopped" {
                ov.send(&json!({ "cmd": "say", "say": say }));
            } else {
                ov.send(&json!({ "cmd": "hide" }));
            }
        }
    }
    a.set_phase(if keep { Phase::Awaiting } else { Phase::Idle });
    a.cancel.store(false, Ordering::SeqCst);
    if !pin {
        schedule_overlay_quit(app);
    }
}

/// After a moment without anything to show, the overlay process exits (nothing stays in RAM).
fn schedule_overlay_quit(app: &AppHandle) {
    let run_at = ctl(app).assist.run_id.load(Ordering::SeqCst);
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(LINGER).await;
        let a = &app.state::<AppState>().assist;
        if a.phase() != Phase::Working && a.run_id.load(Ordering::SeqCst) == run_at && !a.pinned.load(Ordering::SeqCst) {
            if let Some(ov) = a.overlay.lock().unwrap().take() {
                ov.quit();
            }
        }
    });
}

async fn drive(app: &AppHandle, server: &crate::server_config::ServerConfig, goal: &str, speak: bool, id: u64) -> End {
    let a = &ctl(app).assist;
    let cfg = match crate::voice::fetch_json(server, "/api/v1/screen/config", Duration::from_millis(3000)).await {
        Some(c) => c,
        None => return End::Failed("I can't reach the Pacteus server (or it is too old for the screen assistant). Restart it and try again.".into()),
    };
    let max_steps = cfg.get("max_steps").and_then(Value::as_u64).unwrap_or(10).clamp(1, 30) as usize;
    let private: Vec<String> = cfg
        .get("private_apps")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect())
        .unwrap_or_default();
    let sp = Screenpipe::new();
    let mut history: Vec<Value> = Vec::new();
    let mut last_action: Option<DateTime<Utc>> = None;
    let may_act = cfg.get("control").and_then(Value::as_str).map_or(false, |c| c == "ask" || c == "auto");
    let mut shown_note = false;
    let mut told_fallback = false;

    for step in 0..max_steps {
        if a.cancelled() || a.run_id.load(Ordering::SeqCst) != id {
            return End::Stopped;
        }
        if a.pinned.swap(false, Ordering::SeqCst) {
            // The pointer from the last answer would be in the picture, and the model would see it. Take it away first.
            if let Some(ov) = a.overlay.lock().unwrap().as_mut() {
                ov.send(&json!({ "cmd": "hide" }));
            }
            last_action = Some(Utc::now());
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
        emit(app, "looking", json!({ "step": step + 1, "max": max_steps }));
        let wait = if last_action.is_some() { Duration::from_millis(3500) } else { Duration::ZERO };
        let geo = geometry(app).await;
        let source_pref = std::env::var("PACTEUS_SCREEN_SOURCE").unwrap_or_else(|_| "auto".into());
        let frame = match screen_capture::grab(&sp, &source_pref, last_action, wait, &geo).await {
            Ok(g) => {
                if let (Some(why), false) = (&g.fallback_reason, told_fallback) {
                    told_fallback = true;
                    emit(app, "note", json!({ "say": format!("{why} Using my own screenshots instead (no element hints, a little less exact).") }));
                }
                g.frame
            }
            Err(e) => return End::Failed(e),
        };
        if a.cancelled() {
            return End::Stopped;
        }
        if crate::collector_agent::is_denied(&private, &frame.app, &frame.window, "") {
            // Nothing leaves this computer: the screenshot is dropped here.
            return End::Failed(format!("I won't look at {}: it is on your private-apps list.", if frame.app.is_empty() { "this window" } else { &frame.app }));
        }
        emit(app, "thinking", json!({ "step": step + 1, "max": max_steps, "source": if frame.source == screen_capture::Source::Screenpipe { "screenpipe" } else { "screenshot" } }));
        let reply = match request_step(server, goal, &frame, &history, step).await {
            Ok(r) => r,
            Err(e) => return End::Failed(e),
        };
        if a.cancelled() {
            return End::Stopped;
        }
        let action = reply.get("action").and_then(Value::as_str).unwrap_or("tell").to_string();
        let say = reply.get("say").and_then(Value::as_str).unwrap_or("").to_string();
        let label = reply.get("label").and_then(Value::as_str).unwrap_or("").to_string();
        let text = reply.get("text").and_then(Value::as_str).unwrap_or("").to_string();
        let key = reply.get("key").and_then(Value::as_str).unwrap_or("").to_string();
        let mode = reply.get("mode").and_then(Value::as_str).unwrap_or("show").to_string();
        let finished = reply.get("finished").and_then(Value::as_bool).unwrap_or(false);
        let needs_ok = reply.get("confirm").and_then(Value::as_bool).unwrap_or(false);
        let (x, y) = (reply.get("x").and_then(Value::as_f64), reply.get("y").and_then(Value::as_f64));
        let step_tag = format!("{}/{}", step + 1, max_steps);
        if !shown_note {
            shown_note = true;
            if let Some(why) = reply.get("why").and_then(Value::as_str).filter(|w| !w.is_empty()) {
                emit(app, "note", json!({ "say": why }));
            }
        }
        emit(app, "step", json!({ "say": say, "label": label, "action": action, "mode": mode, "step": step + 1, "max": max_steps }));
        say_aloud(app, speak, &say);
        history.push(json!({ "action": action, "label": label, "say": say }));

        // A point the server asked for, or one we fall back to when we cannot act.
        let acting = matches!(action.as_str(), "click" | "double_click" | "right_click" | "type" | "key" | "scroll");
        if acting && !may_act {
            // should not happen (the server only says "do" with permission) but never act without it
            if let (Some(x), Some(y)) = (x, y) {
                overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": step_tag }));
            }
            return End::Done(say);
        }

        match action.as_str() {
            "done" => return End::Done(if say.is_empty() { "Done.".into() } else { say }),
            "ask" => return End::Asked(if say.is_empty() { "What should I do here?".into() } else { say }),
            "wait" => {
                tokio::time::sleep(Duration::from_millis(1500)).await;
                last_action = Some(Utc::now());
            }
            "point" | "tell" => {
                match (x, y) {
                    (Some(x), Some(y)) => overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": step_tag })),
                    _ => overlay_send(app, json!({ "cmd": "say", "say": say, "step": step_tag })),
                }
                if finished {
                    // "Find the …": the pointer is the answer. It stays until you act on the screen or ask something else.
                    if let (Some(x), Some(y)) = (x, y) {
                        watch_pointer(app, &frame, (x, y), id);
                    }
                    return End::Done(say);
                }
                if mode == "show" {
                    // Teaching: let the person do it, then look again.
                    emit(app, "waiting", json!({ "say": say, "step": step + 1, "max": max_steps }));
                    match wait_for_user(app, &sp, &frame, (x, y), id).await {
                        Waited::Stopped => return End::Stopped,
                        Waited::TimedOut => return End::Done("I'll stop here. Press the hotkey to ask again.".into()),
                        Waited::Moved => {}
                    }
                } else {
                    tokio::time::sleep(Duration::from_millis(1400)).await;
                }
                last_action = Some(Utc::now());
            }
            _ => {
                // click / double_click / right_click / type / key / scroll
                if let (Some(x), Some(y)) = (x, y) {
                    overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": step_tag }));
                    tokio::time::sleep(Duration::from_millis(overlay::glide_ms(900.0) as u64 + 150)).await;
                } else {
                    overlay_send(app, json!({ "cmd": "say", "say": say, "step": step_tag }));
                }
                if needs_ok {
                    match ask_to_confirm(app, &action, &label, &text, &key, &say, id).await {
                        YES => {}
                        _ if a.cancelled() => return End::Stopped,
                        _ => return End::Declined,
                    }
                }
                if a.cancelled() {
                    return End::Stopped;
                }
                if let Err(e) = perform(app, &action, x, y, &text, &key).await {
                    // Cannot control the desktop (declined dialog, no portal…): keep helping by pointing.
                    emit(app, "note", json!({ "say": format!("{e} I'll point things out instead.") }));
                    if let (Some(x), Some(y)) = (x, y) {
                        overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": step_tag }));
                    }
                    return End::Failed(e);
                }
                overlay_send(app, json!({ "cmd": "click" }));
                last_action = Some(Utc::now());
            }
        }
    }
    End::Done(format!("I've used my {max_steps} steps. Tell me what to do next, or raise the limit in Settings."))
}

async fn request_step(
    server: &crate::server_config::ServerConfig,
    goal: &str,
    frame: &Frame,
    history: &[Value],
    step: usize,
) -> Result<Value, String> {
    let body = json!({
        "goal": goal,
        "image_b64": base64::engine::general_purpose::STANDARD.encode(&frame.jpeg),
        "mime": "image/jpeg",
        "width": frame.width,
        "height": frame.height,
        "elements": frame.elements,
        "history": history,
        "step": step,
        "app": frame.app,
        "window": frame.window,
    });
    let client = reqwest::Client::builder().timeout(Duration::from_secs(200)).build().map_err(|e| e.to_string())?;
    let mut req = client.post(server.url("/api/v1/screen/step")).json(&body);
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|_| "I can't reach the Pacteus server.".to_string())?;
    if !resp.status().is_success() {
        return Err(crate::voice::error_text(resp, "The screen assistant failed").await);
    }
    resp.json::<Value>().await.map_err(|_| "The server sent something unexpected.".to_string())
}

enum Waited {
    Moved,
    Stopped,
    TimedOut,
}

/// Where our own drawing sits (the pointer and its caption) and where the assistant's window lives: changes there are not
/// something you did.
fn own_areas(app: &AppHandle, target: Option<(f64, f64)>) -> Vec<screen_capture::Area> {
    let mut areas = Vec::new();
    if let Some((x, y)) = target {
        areas.push((x - 0.22, y - 0.20, x + 0.22, y + 0.20));
    }
    if let Some(w) = app.get_webview_window("companion") {
        if let (Ok(pos), Ok(size), Ok(Some(mon))) = (w.outer_position(), w.outer_size(), w.current_monitor()) {
            let f = mon.scale_factor().max(0.5);
            let (mx, my, mw, mh) = (mon.position().x as f64 / f, mon.position().y as f64 / f, mon.size().width as f64 / f, mon.size().height as f64 / f);
            if mw > 0.0 && mh > 0.0 {
                let (l, t) = ((pos.x as f64 / f - mx) / mw, (pos.y as f64 / f - my) / mh);
                let (r, b) = (l + size.width as f64 / f / mw, t + size.height as f64 / f / mh);
                areas.push((l - 0.02, t - 0.02, r + 0.02, b + 0.02));
            }
        }
    }
    areas
}

/// Looks at the newest recorded frame once; true when the screen is no longer what `shown` was (and it is a new frame).
async fn screen_changed(sp: &Screenpipe, shown: &screen_capture::Thumb, seen: &mut i64, ignore: &[screen_capture::Area]) -> Result<bool, String> {
    let m = sp.latest().await?;
    if m.frame_id == *seen {
        return Ok(false);
    }
    *seen = m.frame_id;
    let bytes = sp.frame_bytes(m.frame_id).await?;
    Ok(screen_capture::thumb(&bytes).map_or(false, |now| screen_capture::changed(shown, &now, ignore)))
}

/// Teaching mode: wait until the screen really changes (you did it), or you press Next, or you stop.
async fn wait_for_user(app: &AppHandle, sp: &Screenpipe, shown: &Frame, target: (Option<f64>, Option<f64>), id: u64) -> Waited {
    let a = &ctl(app).assist;
    a.next.store(false, Ordering::SeqCst);
    let started = Instant::now();
    let mut since_poll = Duration::ZERO;
    let baseline = screen_capture::thumb(&shown.jpeg);
    let ignore = own_areas(app, target.0.zip(target.1));
    let mut seen = shown.frame_id;
    loop {
        if a.cancelled() || a.run_id.load(Ordering::SeqCst) != id {
            return Waited::Stopped;
        }
        if a.next.swap(false, Ordering::SeqCst) {
            return Waited::Moved;
        }
        if started.elapsed() > USER_STEP_TIMEOUT {
            return Waited::TimedOut;
        }
        tokio::time::sleep(Duration::from_millis(150)).await;
        since_poll += Duration::from_millis(150);
        // Not in the first seconds: the pointer is still gliding in and its own caption appears.
        if since_poll >= Duration::from_millis(1200) && started.elapsed() > Duration::from_millis(2500) {
            since_poll = Duration::ZERO;
            if let Some(base) = &baseline {
                if let Ok(true) = screen_changed(sp, base, &mut seen, &ignore).await {
                    tokio::time::sleep(Duration::from_millis(700)).await; // let the screen settle
                    return Waited::Moved;
                }
            }
        }
    }
}

/// The task is over but the pointer stays on the thing you asked about. It goes away when the screen changes (you clicked,
/// scrolled or switched window), when you ask something else, or when you leave assistant mode. Needs Screenpipe frames.
fn watch_pointer(app: &AppHandle, shown: &Frame, target: (f64, f64), run_at: u64) {
    let Some(base) = screen_capture::thumb(&shown.jpeg) else { return };
    let ignore = own_areas(app, Some(target));
    let (app, mut seen) = (app.clone(), shown.frame_id);
    let sp = Screenpipe::new(); // its own client: this task outlives the loop that started it
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(Duration::from_millis(3000)).await; // the pointer is still gliding in
        let (started, mut failures) = (Instant::now(), 0);
        while started.elapsed() < Duration::from_secs(900) {
            let a = &app.state::<AppState>().assist;
            if !a.pinned.load(Ordering::SeqCst) || a.run_id.load(Ordering::SeqCst) != run_at || a.phase() == Phase::Working {
                return;
            }
            match screen_changed(&sp, &base, &mut seen, &ignore).await {
                Ok(true) => {
                    a.pinned.store(false, Ordering::SeqCst);
                    if let Some(ov) = a.overlay.lock().unwrap().as_mut() {
                        ov.send(&json!({ "cmd": "hide" }));
                    }
                    schedule_overlay_quit(&app);
                    return;
                }
                Ok(false) => failures = 0,
                Err(_) => {
                    failures += 1;
                    if failures >= 4 {
                        return; // no recording to watch: the pointer stays until you leave or ask again
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(1200)).await;
        }
    });
}

async fn ask_to_confirm(app: &AppHandle, action: &str, label: &str, text: &str, key: &str, say: &str, id: u64) -> u8 {
    let a = &ctl(app).assist;
    a.confirm.store(PENDING, Ordering::SeqCst);
    emit(app, "confirm", json!({ "say": say, "action": action, "label": label, "text": text, "key": key }));
    let started = Instant::now();
    loop {
        let v = a.confirm.load(Ordering::SeqCst);
        if v != PENDING {
            return v;
        }
        if a.cancelled() || a.run_id.load(Ordering::SeqCst) != id || started.elapsed() > CONFIRM_TIMEOUT {
            return NO;
        }
        tokio::time::sleep(Duration::from_millis(120)).await;
    }
}

// ------------------------------------------------------------------------------------------------ doing things
fn primary_screen(app: &AppHandle) -> (i32, i32) {
    app.primary_monitor()
        .ok()
        .flatten()
        .map(|m| (m.size().width as i32, m.size().height as i32))
        .unwrap_or((1920, 1080))
}

/// The monitor we work on (the one the portal controls, else the primary one) and all monitors, in logical pixels.
async fn geometry(app: &AppHandle) -> screen_capture::Geometry {
    let logical = |m: &tauri::Monitor| {
        let f = m.scale_factor().max(0.5);
        ((m.position().x as f64 / f).round() as i32, (m.position().y as f64 / f).round() as i32, (m.size().width as f64 / f).round() as i32, (m.size().height as f64 / f).round() as i32)
    };
    let all: Vec<_> = app.available_monitors().unwrap_or_default().iter().map(logical).collect();
    let controlled = {
        let state = ctl(app);
        let guard = state.assist.control.lock().await;
        guard.as_ref().and_then(|c| c.monitor())
    };
    let target = controlled.or_else(|| app.primary_monitor().ok().flatten().map(|m| logical(&m))).or_else(|| all.first().copied());
    screen_capture::Geometry { target, all }
}

/// Opens the input backend once per session (the portal may show its approval dialog the first time ever).
async fn ensure_control(app: &AppHandle) -> Result<(), String> {
    let state = ctl(app);
    let mut guard = state.assist.control.lock().await;
    if guard.is_some() {
        return Ok(());
    }
    let pref = state.assist.settings.lock().unwrap().input.clone();
    let cfg_root = dirs::config_dir().unwrap_or_else(|| PathBuf::from("."));
    let saved = input::load_token(&input::token_path(&cfg_root)).is_some();
    emit(app, "approval", json!({ "say": if saved { "Getting desktop control…" } else { "Approve desktop control in the system dialog. It is asked once and remembered." } }));
    let c = Control::open(&pref, &cfg_root, primary_screen(app)).await?;
    if let Some((x, y, w, h)) = c.monitor() {
        overlay_send(app, json!({ "cmd": "setup", "x": x, "y": y, "w": w, "h": h }));
    }
    *guard = Some(c);
    Ok(())
}

async fn perform(app: &AppHandle, action: &str, x: Option<f64>, y: Option<f64>, text: &str, key: &str) -> Result<(), String> {
    ensure_control(app).await?;
    // Keystrokes go to the focused window. If that is Pacteus' own floating window, step aside first.
    let typing = matches!(action, "type" | "key");
    let hid = typing && hide_companion_if_focused(app).await;
    let result = {
        let state = ctl(app);
        let guard = state.assist.control.lock().await;
        let c = guard.as_ref().ok_or("Desktop control is not available.")?;
        match (action, x, y) {
            ("click", Some(x), Some(y)) => c.click(x, y, Button::Left, 1).await,
            ("double_click", Some(x), Some(y)) => c.click(x, y, Button::Left, 2).await,
            ("right_click", Some(x), Some(y)) => c.click(x, y, Button::Right, 1).await,
            ("type", px, py) => {
                if let (Some(x), Some(y)) = (px, py) {
                    c.click(x, y, Button::Left, 1).await?; // focus the field first
                    tokio::time::sleep(Duration::from_millis(150)).await;
                }
                c.type_text(text).await
            }
            ("key", _, _) => c.key(key).await,
            ("scroll", _, _) => c.scroll(text != "up", 4).await,
            _ => Err("I did not get a place to click.".to_string()),
        }
    };
    if hid {
        tokio::time::sleep(Duration::from_millis(250)).await;
        ctl(app).window_controller.dispatch(app, WindowInput::SummonFloating);
    }
    result
}

async fn hide_companion_if_focused(app: &AppHandle) -> bool {
    let focused = app.get_webview_window("companion").map(|w| w.is_focused().unwrap_or(false)).unwrap_or(false);
    if focused {
        ctl(app).window_controller.dispatch(app, WindowInput::HideFloatingToTray);
        tokio::time::sleep(Duration::from_millis(350)).await;
    }
    focused
}

/// Sends one command to the on-screen cursor, starting it on first use.
fn overlay_send(app: &AppHandle, cmd: Value) {
    let a = &ctl(app).assist;
    if a.overlay_failed.load(Ordering::SeqCst) {
        return;
    }
    match cmd.get("cmd").and_then(Value::as_str) {
        Some("point") => a.pinned.store(true, Ordering::SeqCst),
        Some("hide") | Some("say") => a.pinned.store(false, Ordering::SeqCst),
        _ => {}
    }
    let mut g = a.overlay.lock().unwrap();
    if g.as_mut().map_or(false, |o| !o.alive()) {
        *g = None;
    }
    if g.is_none() {
        match Overlay::spawn() {
            Ok(o) => *g = Some(o),
            Err(e) => {
                a.overlay_failed.store(true, Ordering::SeqCst);
                drop(g);
                emit(app, "note", json!({ "say": format!("{e} I'll describe things in words here instead.") }));
                return;
            }
        }
    }
    if let Some(o) = g.as_mut() {
        o.send(&cmd);
    }
}

// ------------------------------------------------------------------------------------------------ setup checks
#[derive(Serialize)]
pub struct StatusDto {
    pub screenpipe_ok: bool,
    pub screenpipe_message: String,
    pub overlay_ok: bool,
    pub overlay_message: String,
    pub session: String,
    pub has_saved_approval: bool,
    pub xdotool: bool,
    pub ydotool: bool,
    pub backends: Vec<&'static str>,
}

pub async fn status(app: &AppHandle) -> StatusDto {
    let sp = Screenpipe::new();
    let (screenpipe_ok, screenpipe_message) = match sp.reachable().await {
        Ok(()) => match sp.vision_problem().await {
            // The assistant still works: it takes its own screenshots when Screenpipe is not capturing.
            Some(problem) => (true, format!("{problem} Pacteus will take its own screenshots instead (try: systemctl --user restart pacteus-screenpipe).")),
            None => match sp.latest().await {
                Ok(m) => (true, format!("Screenpipe is recording (latest frame from {}).", if m.app.is_empty() { "the screen" } else { &m.app })),
                Err(e) => (false, e),
            },
        },
        Err(e) => (false, format!("{e} Pacteus will take its own screenshots instead.")),
    };
    let x_display = std::env::var_os("DISPLAY").is_some();
    let cfg_root = dirs::config_dir().unwrap_or_else(|| PathBuf::from("."));
    let pref = ctl(app).assist.settings.lock().unwrap().input.clone();
    let (xd, yd) = (input::which("xdotool").is_some(), input::which("ydotool").is_some());
    StatusDto {
        screenpipe_ok,
        screenpipe_message,
        overlay_ok: x_display && cfg!(target_os = "linux"),
        overlay_message: if x_display {
            "The on-screen cursor can be drawn (through XWayland).".into()
        } else {
            "No X display found, so the on-screen cursor cannot be drawn. Pacteus will describe things in words.".into()
        },
        session: if input::session_is_x11() { "x11".into() } else { "wayland".into() },
        has_saved_approval: input::load_token(&input::token_path(&cfg_root)).is_some(),
        xdotool: xd,
        ydotool: yd,
        backends: input::order(&pref, input::session_is_x11(), xd, yd).into_iter().map(|k| k.label()).collect(),
    }
}

/// Runs the approval once (the system dialog) and saves it, so the first real use does not interrupt anything.
pub async fn grant_control(app: &AppHandle) -> Result<String, String> {
    if ctl(app).assist.phase() == Phase::Working {
        return Err("Pacteus is busy right now.".into());
    }
    ensure_control(app).await?;
    let state = ctl(app);
    let taken = state.assist.control.lock().await.take();
    let kind = taken.as_ref().map(|c| c.kind());
    if let Some(c) = taken {
        c.close().await;
    }
    Ok(match kind {
        Some(input::Kind::Portal) => "Approved. Pacteus saved the approval, so the system dialog should not appear again.".into(),
        Some(k) => format!("Ready: Pacteus will use {}. No approval dialog is needed.", k.label()),
        None => "Ready.".into(),
    })
}

pub fn forget_approval() {
    let cfg_root = dirs::config_dir().unwrap_or_else(|| PathBuf::from("."));
    input::forget_token(&input::token_path(&cfg_root));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_default_and_round_trip() {
        let s = AssistSettings::default();
        assert!(s.enabled && s.hotkey == "Ctrl+Alt+A" && s.input == "auto");
        let back: AssistSettings = serde_json::from_str(r#"{"enabled":false,"hotkey":"Ctrl+Alt+K"}"#).unwrap();
        assert_eq!((back.enabled, back.hotkey.as_str(), back.input.as_str()), (false, "Ctrl+Alt+K", "auto"));
        let dir = std::env::temp_dir().join(format!("pacteus-assist-{}", std::process::id()));
        let p = settings_path(&dir);
        assert_eq!(load_settings(&p), AssistSettings::default());
        save_settings(&p, &back).unwrap();
        assert_eq!(load_settings(&p), back);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn controller_starts_idle() {
        let c = AssistController::new(AssistSettings::default());
        assert_eq!(c.phase(), Phase::Idle);
        assert!(!c.cancelled());
    }
}

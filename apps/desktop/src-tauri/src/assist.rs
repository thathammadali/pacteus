//! Screen assistant ("Assistance mode"). A hotkey (or `pacteus --assist-toggle`) opens it; you type or say what you need;
//! Pacteus looks at the screen (Screenpipe), asks the vision model for ONE next step, and either
//!   - points at it with a virtual cursor (and waits until you did it, then looks again), or
//!   - clicks / types it itself, then looks again,
//! until the goal is reached, retries run out, or you press the hotkey again / Esc.
//!
//! Apps with an integration (a YAML file on the server, see docs/INTEGRATIONS.md) are driven by their own shortcuts and
//! commands first; the vision loop is for everything else and for the visual parts of a task. There is no step limit
//! (a task is as long as it needs to be): only *failures* are counted, and shown as "Retrying (n/max)".
//!
//! Stopping and talking while a task runs: every wait in here races an `Interrupt` (stop, or a steer), so a stop takes
//! effect within about 40 ms and also drops the request to the model that is in flight. A message typed mid-task is judged
//! by the server (stop / replace / adapt / queue).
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
use std::collections::VecDeque;
use std::future::Future;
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
/// The answer to a confirmation that is no longer relevant because you changed the task while it was waiting.
const CHANGED: u8 = 3;
/// A runaway guard, not a limit anyone should meet: a long task is not an error.
const HARD_STEP_CAP: usize = 80;
/// The same failure this many times in a row is not going to fix itself.
const SAME_ERROR_LIMIT: u32 = 3;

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
    /// Failed tries in this task (a click that changed nothing, a model that did not answer, a shortcut that did not work).
    retries: AtomicU32,
    /// Failed tries in a row. "Retrying (n/max)" is shown only while this is above zero.
    streak: AtomicU32,
    max_retries: AtomicU32,
    /// Bumped when a message changes the running task. The loop notices at once, drops what it was waiting for and re-plans.
    steer_seq: AtomicU64,
    steer_goal: Mutex<Option<String>>,
    /// Requests that arrived while a task was running and wait their turn.
    queue: Mutex<VecDeque<String>>,
    /// Set when the running task is being replaced: the queue (which then starts with the replacement) must survive the stop.
    keep_queue: AtomicBool,
    /// The task that is running and what has been done for it, for deciding what a new message means.
    goal: Mutex<String>,
    progress: Mutex<Vec<String>>,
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
            retries: AtomicU32::new(0),
            streak: AtomicU32::new(0),
            max_retries: AtomicU32::new(10),
            steer_seq: AtomicU64::new(0),
            steer_goal: Mutex::new(None),
            queue: Mutex::new(VecDeque::new()),
            keep_queue: AtomicBool::new(false),
            goal: Mutex::new(String::new()),
            progress: Mutex::new(Vec::new()),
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

    /// "Retrying (2/10)" while a try is being repeated after a failure, else nothing. This is the only count the person sees.
    fn retry_label(&self) -> String {
        if self.streak.load(Ordering::SeqCst) > 0 {
            format!("Retrying ({}/{})", self.retries.load(Ordering::SeqCst), self.max_retries.load(Ordering::SeqCst))
        } else {
            String::new()
        }
    }
}

fn emit(app: &AppHandle, phase: &str, extra: Value) {
    let a = &ctl(app).assist;
    let retrying = a.streak.load(Ordering::SeqCst) > 0;
    let mut payload = json!({
        "phase": phase,
        "retry": if retrying { a.retries.load(Ordering::SeqCst) } else { 0 },
        "max_retries": a.max_retries.load(Ordering::SeqCst),
        "queued": a.queue.lock().unwrap().len(),
    });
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

// ------------------------------------------------------------------------------------------------ interrupting
/// Why the work in progress has to be dropped right now.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Interrupt {
    /// Stop (button, Esc, hotkey, "stop"), a replacing request, or leaving assistant mode.
    Stop,
    /// A message changed the task: re-plan with the new goal, keep what was done.
    Steer,
}

fn interrupted(a: &AssistController, id: u64, seen: u64) -> Option<Interrupt> {
    if a.cancelled() || a.run_id.load(Ordering::SeqCst) != id {
        Some(Interrupt::Stop)
    } else if a.steer_seq.load(Ordering::SeqCst) != seen {
        Some(Interrupt::Steer)
    } else {
        None
    }
}

/// Runs `fut`, but gives it up within 40 ms of a stop or a change of task. Dropping the future closes its connection, so the
/// server (and the model behind it) stops working on it too.
async fn guarded<T>(a: &AssistController, id: u64, seen: u64, fut: impl Future<Output = T>) -> Result<T, Interrupt> {
    if let Some(i) = interrupted(a, id, seen) {
        return Err(i);
    }
    tokio::pin!(fut);
    loop {
        tokio::select! {
            r = &mut fut => return Ok(r),
            _ = tokio::time::sleep(Duration::from_millis(40)) => {
                if let Some(i) = interrupted(a, id, seen) {
                    return Err(i);
                }
            }
        }
    }
}

/// A sleep that a stop or a change of task cuts short.
async fn nap(a: &AssistController, id: u64, seen: u64, d: Duration) -> Result<(), Interrupt> {
    guarded(a, id, seen, tokio::time::sleep(d)).await
}

// ------------------------------------------------------------------------------------------------ entry points
/// Hotkey / tray / socket. Off: switch assistant mode on. Working: stop the task (mode stays on). Waiting for you: switch it off.
pub fn toggle(app: &AppHandle) {
    match ctl(app).assist.phase() {
        Phase::Idle => begin(app),
        Phase::Working => stop(app),
        Phase::Awaiting => end_session(app),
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
    a.queue.lock().unwrap().clear();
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

/// "show me how…", "how do I…": the user wants to be shown, not to have it done.
fn looks_like_teach(goal: &str) -> bool {
    let g = goal.to_lowercase();
    ["show me how", "how do i", "how to ", "teach me", "walk me through", "explain how"].iter().any(|p| g.contains(p))
}

/// "stop", "cancel", "never mind"…: matched here, without asking the server, so that saying it works instantly.
fn is_stop_command(text: &str) -> bool {
    let lower: String = text.to_lowercase().chars().filter(|c| c.is_alphanumeric() || c.is_whitespace() || *c == '\'').collect();
    let mut t = lower.split_whitespace().collect::<Vec<_>>().join(" ");
    for lead in ["ok ", "okay ", "please ", "hey ", "pacteus "] {
        if let Some(rest) = t.strip_prefix(lead) {
            t = rest.to_string();
        }
    }
    for tail in [" please", " now", " it"] {
        if let Some(rest) = t.strip_suffix(tail) {
            t = rest.to_string();
        }
    }
    matches!(
        t.as_str(),
        "stop" | "stop that" | "stop this" | "stop everything" | "stop the task" | "cancel" | "cancel that" | "cancel this" | "cancel everything"
            | "abort" | "halt" | "quit" | "enough" | "that's enough" | "thats enough" | "never mind" | "nevermind" | "forget it" | "forget that"
            | "wait" | "hold on" | "hold up" | "pause"
    )
}

/// What you typed or said. A pending question from Pacteus is answered instead of starting over. While a task is running the
/// message is an intervention: "stop" stops at once; anything else is judged by the server (see `intervene`).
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
            if is_stop_command(&text) {
                stop(app);
                return;
            }
            let app = app.clone();
            tauri::async_runtime::spawn(async move { intervene(app, text, by_voice).await });
        }
    }
}

/// The chat (typed or spoken) asked Pacteus to do something on the screen: the same agent, acting. Starts the assistant if
/// it is idle, or treats it like a message sent while a task runs (stop / replace / adapt / queue).
pub fn run_from_chat(app: &AppHandle, goal: String) {
    let goal = goal.trim().to_string();
    if goal.is_empty() || !ctl(app).assist.settings.lock().unwrap().enabled {
        return;
    }
    if ctl(app).assist.phase() == Phase::Idle {
        begin(app);
    }
    submit(app, goal, false);
}

/// A message arrived while a task is running. The server says what it means: stop, replace the task, adapt the running task,
/// or queue it for afterwards. If the server cannot say, it is queued: nothing is lost and "stop" still works.
async fn intervene(app: AppHandle, text: String, by_voice: bool) {
    let server = crate::current_server(&app);
    let (goal, progress, queued) = {
        let state = ctl(&app);
        let a = &state.assist;
        let goal = a.goal.lock().unwrap().clone();
        let progress = a.progress.lock().unwrap().iter().rev().take(8).rev().cloned().collect::<Vec<_>>();
        let queued = a.queue.lock().unwrap().iter().cloned().collect::<Vec<_>>();
        (goal, progress, queued)
    };
    let body = json!({ "message": text, "current_goal": goal, "progress": progress, "queued": queued });
    let verdict = post_json(&server, "/api/v1/screen/intervene", &body, Duration::from_secs(8)).await.ok();
    let decision = verdict.as_ref().and_then(|v| v.get("decision")).and_then(Value::as_str).unwrap_or("queue").to_string();
    let new_goal = verdict
        .as_ref()
        .and_then(|v| v.get("goal"))
        .and_then(Value::as_str)
        .filter(|g| !g.trim().is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| text.clone());
    let say = verdict
        .as_ref()
        .and_then(|v| v.get("say"))
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or("Okay, I'll do that when this is finished.")
        .to_string();

    let state = ctl(&app);
    let a = &state.assist;
    match a.phase() {
        Phase::Idle => return,
        // the task ended while the server was thinking: this is simply the next request
        Phase::Awaiting => {
            if decision != "stop" {
                start_run(&app, new_goal, by_voice);
            }
            return;
        }
        Phase::Working => {}
    }
    match decision.as_str() {
        "stop" => stop(&app),
        "replace" => {
            {
                let mut q = a.queue.lock().unwrap();
                q.clear();
                q.push_front(new_goal);
            }
            a.keep_queue.store(true, Ordering::SeqCst);
            emit(&app, "note", json!({ "say": say }));
            a.cancel.store(true, Ordering::SeqCst);
            a.confirm.store(NO, Ordering::SeqCst);
        }
        "adapt" => {
            *a.steer_goal.lock().unwrap() = Some(new_goal);
            a.steer_seq.fetch_add(1, Ordering::SeqCst);
            a.confirm.store(CHANGED, Ordering::SeqCst);
            emit(&app, "note", json!({ "say": say }));
        }
        _ => {
            let waiting = {
                let mut q = a.queue.lock().unwrap();
                q.push_back(new_goal);
                q.len()
            };
            emit(&app, "note", json!({ "say": format!("{say} ({waiting} waiting)") }));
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
    a.retries.store(0, Ordering::SeqCst);
    a.streak.store(0, Ordering::SeqCst);
    a.progress.lock().unwrap().clear();
    *a.steer_goal.lock().unwrap() = None;
    let goal = match a.pending_goal.lock().unwrap().take() {
        Some(prev) => format!("{prev}\n(The user answered your question: {text})"),
        None => text,
    };
    *a.goal.lock().unwrap() = goal.clone();
    let id = a.run_id.fetch_add(1, Ordering::SeqCst) + 1;
    let app = app.clone();
    tauri::async_runtime::spawn(async move { run(app, goal, by_voice, id).await });
}

/// Stop (button / Esc / hotkey / "stop"): drops whatever the task is waiting for within a fraction of a second, and forgets
/// what was queued. With nothing running it leaves assistant mode instead.
pub fn stop(app: &AppHandle) {
    let a = &ctl(app).assist;
    match a.phase() {
        Phase::Idle => {}
        Phase::Working => {
            a.queue.lock().unwrap().clear();
            a.keep_queue.store(false, Ordering::SeqCst);
            a.cancel.store(true, Ordering::SeqCst);
            a.confirm.store(NO, Ordering::SeqCst);
            emit(app, "note", json!({ "say": "Stopping…" }));
        }
        Phase::Awaiting => end_session(app),
    }
}

/// Leave assistant mode (Exit button): interrupts a running task too.
pub fn end_session(app: &AppHandle) {
    let a = &ctl(app).assist;
    if a.phase() == Phase::Idle {
        return;
    }
    a.session.store(false, Ordering::SeqCst);
    a.queue.lock().unwrap().clear();
    a.keep_queue.store(false, Ordering::SeqCst);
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
    /// A message changed the task: start over from the screen as it is, with this goal.
    Steered(String),
}

/// What one task remembers while it runs (it survives a change of task).
struct RunState {
    history: Vec<Value>,
    last_action: Option<DateTime<Utc>>,
    shown_note: bool,
    told_fallback: bool,
    steps: usize,
    /// The `steer_seq` this task has already acted on.
    seen: u64,
    may_act: bool,
    private: Vec<String>,
    configured: bool,
    last_error: String,
    same_error: u32,
    /// How the screen looked before the last click or keystroke, to notice that it did nothing.
    prev: Option<(screen_capture::Thumb, DateTime<Utc>, String)>,
    told_integration: bool,
    /// Desktop control is Off in Settings, but the user said "yes, do it" for this one task.
    task_control: Option<String>,
}

impl RunState {
    fn new(seen: u64) -> Self {
        Self {
            history: Vec::new(),
            last_action: None,
            shown_note: false,
            told_fallback: false,
            steps: 0,
            seen,
            may_act: false,
            private: Vec::new(),
            configured: false,
            last_error: String::new(),
            same_error: 0,
            prev: None,
            told_integration: false,
            task_control: None,
        }
    }
}

/// An interrupt, as the way the task ends: stopped, or re-planned with the goal the message produced.
fn end_for(app: &AppHandle, st: &mut RunState, why: Interrupt) -> End {
    match why {
        Interrupt::Stop => End::Stopped,
        Interrupt::Steer => {
            let a = &ctl(app).assist;
            st.seen = a.steer_seq.load(Ordering::SeqCst);
            let goal = a.steer_goal.lock().unwrap().take().unwrap_or_else(|| a.goal.lock().unwrap().clone());
            *a.goal.lock().unwrap() = goal.clone();
            End::Steered(goal)
        }
    }
}

/// A try failed. Counts towards the limit and shows "Retrying (n/max)". Ends the task when the limit is passed.
fn note_failure(app: &AppHandle, why: &str) -> Result<(), End> {
    let a = &ctl(app).assist;
    let n = a.retries.fetch_add(1, Ordering::SeqCst) + 1;
    a.streak.fetch_add(1, Ordering::SeqCst);
    let max = a.max_retries.load(Ordering::SeqCst);
    if n > max {
        return Err(End::Failed(format!("I tried {max} times and it still didn't work ({}). Tell me how you'd like me to proceed, or ask again.", why.trim_end_matches('.'))));
    }
    emit(app, "note", json!({ "say": format!("{} ({})", a.retry_label(), why.trim_end_matches('.')) }));
    Ok(())
}

fn note_success(app: &AppHandle) {
    ctl(app).assist.streak.store(0, Ordering::SeqCst);
}

fn log_progress(app: &AppHandle, text: &str) {
    if !text.trim().is_empty() {
        let a = &ctl(app).assist;
        let mut p = a.progress.lock().unwrap();
        p.push(text.chars().take(120).collect());
        let over = p.len().saturating_sub(30);
        p.drain(..over);
    }
}

async fn run(app: AppHandle, goal: String, by_voice: bool, id: u64) {
    let server = crate::current_server(&app);
    let speak = {
        let mode = crate::speech::mode(&server).await;
        mode == "always" || (mode == "voice" && by_voice)
    };
    let mut goal = goal;
    let mut st = RunState::new(ctl(&app).assist.steer_seq.load(Ordering::SeqCst));
    let end = loop {
        match drive(&app, &server, &goal, speak, id, &mut st).await {
            End::Steered(g) => {
                goal = g;
                emit(&app, "note", json!({ "say": "Adjusting to what you said." }));
            }
            other => break other,
        }
    };
    match end {
        End::Done(say) => {
            finish(&app, "done", &say).await;
            run_next(&app);
        }
        End::Asked(q) => {
            *ctl(&app).assist.pending_goal.lock().unwrap() = Some(goal);
            say_aloud(&app, speak, &q);
            // Stay open: the answer continues the same goal.
            ctl(&app).assist.set_phase(Phase::Awaiting);
            emit(&app, "awaiting", json!({ "say": q, "question": true }));
        }
        End::Stopped => {
            finish(&app, "stopped", "Stopped.").await;
            // replaced by a new request: that one is first in the queue and starts now
            if ctl(&app).assist.keep_queue.swap(false, Ordering::SeqCst) {
                run_next(&app);
            }
        }
        End::Declined => {
            drop_queue(&app);
            finish(&app, "stopped", "Okay, I stopped without doing that.").await;
        }
        End::Failed(msg) => {
            drop_queue(&app);
            finish(&app, "error", &msg).await;
        }
        End::Steered(_) => unreachable!("handled in the loop above"),
    }
}

fn drop_queue(app: &AppHandle) {
    let a = &ctl(app).assist;
    let n = {
        let mut q = a.queue.lock().unwrap();
        let n = q.len();
        q.clear();
        n
    };
    if n > 0 {
        emit(app, "note", json!({ "say": format!("I cleared {n} waiting request{} because this one did not finish.", if n == 1 { "" } else { "s" }) }));
    }
}

/// After a task ended well: the next waiting request, if any.
fn run_next(app: &AppHandle) {
    let a = &ctl(app).assist;
    if !a.session.load(Ordering::SeqCst) || a.phase() != Phase::Awaiting {
        return;
    }
    let next = a.queue.lock().unwrap().pop_front();
    if let Some(goal) = next {
        start_run(app, goal, false);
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
    a.streak.store(0, Ordering::SeqCst);
    emit(app, if keep { phase } else { "exited" }, json!({ "say": say }));
    // Closing the input session can take a moment; the next request must not wait for it.
    if let Some(c) = a.control.lock().await.take() {
        tauri::async_runtime::spawn(async move { c.close().await });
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

// ------------------------------------------------------------------------------------------------ plan: integrations first
/// The app an integration is for, as the server describes it (to check that it is in front before keys go to it).
#[derive(Clone, Debug, Default)]
struct AppMatch {
    name: String,
    apps: Vec<String>,
    windows: Vec<String>,
}

impl AppMatch {
    fn from(plan: &Value) -> Self {
        let i = plan.get("integration").cloned().unwrap_or(Value::Null);
        let list = |v: Option<&Value>| -> Vec<String> {
            v.and_then(Value::as_array).map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_lowercase)).collect()).unwrap_or_default()
        };
        Self {
            name: i.get("name").and_then(Value::as_str).unwrap_or("the app").to_string(),
            apps: list(i.get("match").and_then(|m| m.get("apps"))),
            windows: list(i.get("match").and_then(|m| m.get("windows"))),
        }
    }

    fn is_front(&self, app: &str, window: &str) -> bool {
        let (a, w) = (app.to_lowercase(), window.to_lowercase());
        self.apps.iter().any(|t| a.contains(t)) || self.windows.iter().any(|t| w.contains(t))
    }
}

async fn post_json(server: &crate::server_config::ServerConfig, path: &str, body: &Value, timeout: Duration) -> Result<Value, String> {
    let client = reqwest::Client::builder().timeout(timeout).build().map_err(|e| e.to_string())?;
    let mut req = client.post(server.url(path)).json(body);
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|e| e.to_string())?;
    if !resp.status().is_success() {
        return Err(crate::voice::error_text(resp, "The request failed").await);
    }
    resp.json::<Value>().await.map_err(|e| e.to_string())
}

fn platform() -> &'static str {
    if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "macos") {
        "macos"
    } else {
        "linux"
    }
}

async fn configure(app: &AppHandle, server: &crate::server_config::ServerConfig, st: &mut RunState) -> Result<(), End> {
    if st.configured {
        return Ok(());
    }
    let cfg = match crate::voice::fetch_json(server, "/api/v1/screen/config", Duration::from_millis(3000)).await {
        Some(c) => c,
        None => return Err(End::Failed("I can't reach the Pacteus server (or it is too old for the screen assistant). Restart it and try again.".into())),
    };
    let a = &ctl(app).assist;
    let retries = cfg.get("max_retries").or_else(|| cfg.get("max_steps")).and_then(Value::as_u64).unwrap_or(10).clamp(1, 30) as u32;
    a.max_retries.store(retries, Ordering::SeqCst);
    st.private = cfg
        .get("private_apps")
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_owned)).collect())
        .unwrap_or_default();
    st.may_act = cfg.get("control").and_then(Value::as_str).map_or(false, |c| c == "ask" || c == "auto");
    st.configured = true;
    Ok(())
}

async fn drive(app: &AppHandle, server: &crate::server_config::ServerConfig, goal: &str, speak: bool, id: u64, st: &mut RunState) -> End {
    let state = ctl(app);
    let a = &state.assist;
    if let Err(end) = configure(app, server, st).await {
        return end;
    }
    let sp = Screenpipe::new();

    // Control is Off in Settings: rather than only listing steps, offer to do this one task.
    if !st.may_act && st.task_control.is_none() && !looks_like_teach(goal) {
        let say = "Desktop control is off in Settings, so I can only show you the steps. Shall I do it myself this time?";
        match ask_to_confirm(app, "control", "Let me do this task", "", "", say, id, st.seen).await {
            YES => {
                st.may_act = true;
                st.task_control = Some("auto".into());
            }
            CHANGED => return end_for(app, st, Interrupt::Steer),
            _ => {}
        }
    }

    // 1. Is there an integration for the app in front? Shortcuts and commands are faster and exact; the screen is for the rest.
    let (front_app, front_window) = match guarded(a, id, st.seen, screen_capture::foreground_app(&sp)).await {
        Ok(w) => w,
        Err(i) => return end_for(app, st, i),
    };
    let denied = crate::collector_agent::is_denied(&st.private, &front_app, &front_window, "");
    let plan = if denied {
        Value::Null
    } else {
        let body = json!({ "goal": goal, "app": front_app, "window": front_window, "platform": platform(), "control_for_task": st.task_control });
        // the planner may now check tool servers and memory with a model: give it time (Stop still works at once)
        match guarded(a, id, st.seen, post_json(server, "/api/v1/screen/plan", &body, Duration::from_secs(60))).await {
            Err(i) => return end_for(app, st, i),
            Ok(Ok(p)) => p,
            Ok(Err(_)) => Value::Null, // an old server or a slow model: just look at the screen
        }
    };
    let mut plan = plan;
    let mut last_say = String::from("Done.");
    let mut tips: Vec<String> = Vec::new();
    loop {
        let steps: Vec<Value> = plan.get("steps").and_then(Value::as_array).cloned().unwrap_or_default();
        if steps.is_empty() && tips.is_empty() {
            return vision_loop(app, server, goal, speak, id, st, &sp).await;
        }
        let meta = AppMatch::from(&plan);
        if !st.told_integration && steps.iter().any(|s| s.get("kind").and_then(Value::as_str) == Some("ops") && s.get("action").and_then(Value::as_str).map_or(true, |a| a != "code" && a != "mcp")) {
            st.told_integration = true;
            emit(app, "note", json!({ "say": format!("Using {}'s own shortcuts where I can.", meta.name) }));
        }
        // what the planner already did itself (tools from MCP servers, memory), so the user can see which way it went
        if let Some(notes) = plan.get("notes").and_then(Value::as_array) {
            let all: Vec<&str> = notes.iter().filter_map(Value::as_str).filter(|n| !n.is_empty()).collect();
            if !all.is_empty() {
                let n = all.join(" · ");
                emit(app, "note", json!({ "say": n }));
                log_progress(app, &n);
            }
        }
        let mut results: Vec<Value> = Vec::new();
        let total = steps.len();
        for (i, step) in steps.iter().enumerate() {
            if let Some(why) = interrupted(a, id, st.seen) {
                return end_for(app, st, why);
            }
            let kind = step.get("kind").and_then(Value::as_str).unwrap_or("");
            let title = step.get("title").and_then(Value::as_str).unwrap_or("").to_string();
            match kind {
                "tell" => {
                    let say = step.get("say").and_then(Value::as_str).unwrap_or("").to_string();
                    emit(app, "step", json!({ "say": say, "label": title, "action": "tell", "mode": "show" }));
                    log_progress(app, &say);
                    tips.push(say);
                }
                "ops" => match run_ops_step(app, server, &sp, st, id, step, &meta, speak).await {
                    Ok(()) => {
                        note_success(app);
                        last_say = "Done.".into();
                        let got = st.history.last().and_then(|h| h.get("result")).and_then(Value::as_str).unwrap_or("done").to_string();
                        results.push(json!({ "title": title, "ok": true, "result": got }));
                    }
                    Err(OpsFail::Interrupted(why)) => return end_for(app, st, why),
                    Err(OpsFail::Declined) => return End::Declined,
                    Err(OpsFail::Fatal(e)) => return End::Failed(e),
                    Err(OpsFail::Failed(why)) => {
                        if let Err(end) = note_failure(app, &why) {
                            return end;
                        }
                        let is_code = step.get("action").and_then(Value::as_str) == Some("code");
                        if is_code || plan.get("resume").and_then(Value::as_bool).unwrap_or(false) {
                            // a script (or a step the planner is waiting on) failed: tell the planner, which can try another way
                            results.push(json!({ "title": title, "ok": false, "result": why }));
                            continue;
                        }
                        // the shortcut did not do it: do this one step by looking, which also sees what went wrong
                        match vision_loop(app, server, &title, speak, id, st, &sp).await {
                            End::Done(say) => {
                                results.push(json!({ "title": title, "ok": true, "result": say }));
                                last_say = say
                            }
                            other => return other,
                        }
                    }
                },
                _ => {
                    let sub = step.get("goal").and_then(Value::as_str).unwrap_or(goal).to_string();
                    match vision_loop(app, server, &sub, speak, id, st, &sp).await {
                        End::Done(say) if i + 1 < total || plan.get("resume").and_then(Value::as_bool).unwrap_or(false) => {
                            results.push(json!({ "title": title, "ok": true, "result": say }));
                            last_say = say
                        }
                        other => return other,
                    }
                }
            }
        }
        // the planner wants to see what happened before deciding the next steps
        let session = plan.get("session").and_then(Value::as_str).unwrap_or("").to_string();
        if !plan.get("resume").and_then(Value::as_bool).unwrap_or(false) || session.is_empty() {
            break;
        }
        emit(app, "thinking", json!({}));
        let body = json!({ "goal": goal, "app": front_app, "window": front_window, "platform": platform(), "session": session, "results": results, "control_for_task": st.task_control });
        plan = match guarded(a, id, st.seen, post_json(server, "/api/v1/screen/plan", &body, Duration::from_secs(60))).await {
            Err(i) => return end_for(app, st, i),
            Ok(Ok(p)) => p,
            Ok(Err(e)) => return End::Failed(format!("The planner did not answer: {e}")),
        };
    }
    if !tips.is_empty() {
        let say = tips.join(" ");
        overlay_send(app, json!({ "cmd": "say", "say": say, "step": "" }));
        return End::Done(say);
    }
    End::Done(last_say)
}

enum OpsFail {
    Interrupted(Interrupt),
    Declined,
    /// The action did not work (wrong window, no visible effect): look at the screen instead.
    Failed(String),
    /// Pacteus cannot control the desktop at all.
    Fatal(String),
}

impl From<Interrupt> for OpsFail {
    fn from(i: Interrupt) -> Self {
        OpsFail::Interrupted(i)
    }
}

/// One planned action: confirm if needed, make sure the app is in front, press and type, then check that it worked.
async fn run_ops_step(
    app: &AppHandle,
    server: &crate::server_config::ServerConfig,
    sp: &Screenpipe,
    st: &mut RunState,
    id: u64,
    step: &Value,
    meta: &AppMatch,
    speak: bool,
) -> Result<(), OpsFail> {
    let state = ctl(app);
    let a = &state.assist;
    let title = step.get("title").and_then(Value::as_str).unwrap_or("").to_string();
    let say = step.get("say").and_then(Value::as_str).filter(|s| !s.is_empty()).unwrap_or(&title).to_string();
    let ops: Vec<Value> = step.get("ops").and_then(Value::as_array).cloned().unwrap_or_default();
    let needs_focus = step.get("needs_focus").and_then(Value::as_bool).unwrap_or(true);
    if !st.may_act {
        return Err(OpsFail::Failed("desktop control is off".into()));
    }
    emit(app, "step", json!({ "say": say, "label": title, "action": "shortcut", "mode": "do" }));
    overlay_send(app, json!({ "cmd": "say", "say": say, "step": a.retry_label() }));
    say_aloud(app, speak, &say);
    log_progress(app, &say);

    let mut confirmed = false;
    if step.get("confirm").and_then(Value::as_bool).unwrap_or(false) {
        match ask_to_confirm(app, "shortcut", &title, "", "", &say, id, st.seen).await {
            YES => confirmed = true,
            CHANGED => return Err(OpsFail::Interrupted(Interrupt::Steer)),
            _ => {
                return Err(match interrupted(a, id, st.seen) {
                    Some(i) => OpsFail::Interrupted(i),
                    None => OpsFail::Declined,
                })
            }
        }
    }
    if needs_focus {
        ensure_front(app, sp, meta, id, st.seen).await?;
    }
    let ex = step.get("expect").cloned().unwrap_or(Value::Null);
    let (want_title, want_screen) = (
        ex.get("window_changes").and_then(Value::as_bool).unwrap_or(false) || ex.get("window_contains").and_then(Value::as_str).map_or(false, |s| !s.is_empty()),
        ex.get("screen_changes").and_then(Value::as_bool).unwrap_or(false),
    );
    let before_title = if want_title { screen_capture::front_window_now(sp).await.1 } else { String::new() };
    let before_screen = if want_screen { latest_thumb(sp).await } else { None };

    let mut result_text: Option<String> = None;
    for op in &ops {
        if let Some(i) = interrupted(a, id, st.seen) {
            return Err(i.into());
        }
        if let Some(t) = run_op(app, sp, server, id, st.seen, op, confirmed).await? {
            result_text = Some(t);
        }
    }
    st.history.push(json!({ "action": "shortcut", "label": title, "say": say }));
    if let (Some(t), Some(h)) = (result_text.as_ref(), st.history.last_mut()) {
        h["result"] = json!(t.chars().take(300).collect::<String>());
    }
    st.last_action = Some(Utc::now());
    if want_title || want_screen {
        let ok = verify(app, sp, id, st.seen, &ex, &before_title, before_screen.as_ref()).await?;
        if !ok {
            if let Some(h) = st.history.last_mut() {
                h["result"] = json!("it did not seem to change anything");
            }
            return Err(OpsFail::Failed(format!("{title} did not seem to work")));
        }
    }
    Ok(())
}

async fn latest_thumb(sp: &Screenpipe) -> Option<(i64, screen_capture::Thumb)> {
    let m = sp.latest().await.ok()?;
    let bytes = sp.frame_bytes(m.frame_id).await.ok()?;
    Some((m.frame_id, screen_capture::thumb(&bytes)?))
}

/// The app the keys are meant for must be the one in front. Pacteus's own window is moved aside first.
async fn ensure_front(app: &AppHandle, sp: &Screenpipe, meta: &AppMatch, id: u64, seen: u64) -> Result<(), OpsFail> {
    let state = ctl(app);
    let a = &state.assist;
    if guarded(a, id, seen, hide_companion_if_focused(app)).await? {
        nap(a, id, seen, Duration::from_millis(250)).await?;
    }
    let started = Instant::now();
    let (mut last_app, mut last_window) = (String::new(), String::new());
    while started.elapsed() < Duration::from_millis(2500) {
        let (fa, fw) = guarded(a, id, seen, screen_capture::front_window_now(sp)).await?;
        if fa.is_empty() && fw.is_empty() {
            return Ok(()); // nothing tells us where the focus is: go ahead rather than fail for lack of a signal
        }
        if meta.is_front(&fa, &fw) {
            return Ok(());
        }
        (last_app, last_window) = (fa, fw);
        nap(a, id, seen, Duration::from_millis(200)).await?;
    }
    let who = if last_app.is_empty() { last_window } else { last_app };
    Err(OpsFail::Failed(format!("{} is not in front (it is {})", meta.name, if who.is_empty() { "another window".to_string() } else { who })))
}

/// What a step produced, when it reads something (an MCP tool): shown to the person, never typed anywhere.
async fn run_op(
    app: &AppHandle,
    sp: &Screenpipe,
    server: &crate::server_config::ServerConfig,
    id: u64,
    seen: u64,
    op: &Value,
    confirmed: bool,
) -> Result<Option<String>, OpsFail> {
    let state = ctl(app);
    let a = &state.assist;
    let kind = op.get("op").and_then(Value::as_str).unwrap_or("");
    let s = |k: &str| op.get(k).and_then(Value::as_str).unwrap_or("").to_string();
    match kind {
        "key" => {
            guarded(a, id, seen, perform(app, "key", None, None, "", &s("key"))).await?.map_err(OpsFail::Fatal)?;
            nap(a, id, seen, Duration::from_millis(80)).await?;
        }
        "type" => {
            guarded(a, id, seen, perform(app, "type", None, None, &s("text"), "")).await?.map_err(OpsFail::Fatal)?;
            nap(a, id, seen, Duration::from_millis(80)).await?;
        }
        "scroll" => {
            let dir = s("dir");
            guarded(a, id, seen, perform(app, "scroll", None, None, &dir, "")).await?.map_err(OpsFail::Fatal)?;
        }
        "wait" => {
            let ms = op.get("ms").and_then(Value::as_u64).unwrap_or(300).min(15_000);
            nap(a, id, seen, Duration::from_millis(ms)).await?;
        }
        "wait_window" => {
            let timeout = op.get("timeout").and_then(Value::as_u64).unwrap_or(8000).min(30_000);
            if !wait_for_title(app, sp, id, seen, &s("contains"), Duration::from_millis(timeout)).await? {
                return Err(OpsFail::Failed(format!("a window with '{}' did not appear", s("contains"))));
            }
        }
        "exec" | "launch" => {
            let argv: Vec<String> = op.get("argv").and_then(Value::as_array).map(|v| v.iter().filter_map(|x| x.as_str().map(str::to_owned)).collect()).unwrap_or_default();
            guarded(a, id, seen, run_program(&argv, if kind == "launch" { 1 } else { 5 })).await?.map_err(OpsFail::Failed)?;
            if kind == "launch" {
                let want = s("wait_for_window");
                if !want.is_empty() {
                    let timeout = op.get("timeout").and_then(Value::as_u64).unwrap_or(10_000).min(30_000);
                    if !wait_for_title(app, sp, id, seen, &want, Duration::from_millis(timeout)).await? {
                        return Err(OpsFail::Failed(format!("{} did not open", argv.first().map(String::as_str).unwrap_or("the app"))));
                    }
                    nap(a, id, seen, Duration::from_millis(400)).await?;
                }
            }
        }
        "mcp" => {
            let (srv, tool) = (s("server"), s("tool"));
            let mut body = json!({ "server": srv, "tool": tool, "args": op.get("args").cloned().unwrap_or_else(|| json!({})), "confirmed": confirmed, "timeout": 60 });
            let mut tried_confirm = confirmed;
            loop {
                let (status, v) = guarded(a, id, seen, post_mcp_call(server, &body)).await?.map_err(OpsFail::Failed)?;
                if status == 409 && !tried_confirm && v.pointer("/detail/needs_confirmation").and_then(Value::as_bool).unwrap_or(false) {
                    // the server's rules say this tool asks first (the plan could not know: the server had not been started)
                    let q = v.pointer("/detail/message").and_then(Value::as_str).unwrap_or("Use this tool?").to_string();
                    match ask_to_confirm(app, "tool", &tool, "", "", &q, id, seen).await {
                        YES => {
                            body["confirmed"] = json!(true);
                            tried_confirm = true;
                            continue;
                        }
                        CHANGED => return Err(OpsFail::Interrupted(Interrupt::Steer)),
                        _ => {
                            return Err(match interrupted(a, id, seen) {
                                Some(i) => OpsFail::Interrupted(i),
                                None => OpsFail::Declined,
                            })
                        }
                    }
                }
                if !(200..300).contains(&status) {
                    let why = match v.get("detail") {
                        Some(Value::String(t)) => t.clone(),
                        _ => "the tool could not be used".to_string(),
                    };
                    return Err(OpsFail::Failed(why));
                }
                if v.get("is_error").and_then(Value::as_bool).unwrap_or(false) {
                    return Err(OpsFail::Failed(format!("{tool} reported a problem: {}", v.get("text").and_then(Value::as_str).unwrap_or("").chars().take(200).collect::<String>())));
                }
                let text = v.get("text").and_then(Value::as_str).unwrap_or("").trim().to_string();
                if op.get("report").and_then(Value::as_bool).unwrap_or(false) && !text.is_empty() {
                    let shown: String = text.chars().take(900).collect();
                    emit(app, "note", json!({ "say": shown }));
                    overlay_send(app, json!({ "cmd": "say", "say": text.chars().take(240).collect::<String>(), "step": "" }));
                }
                return Ok(if text.is_empty() { None } else { Some(text) });
            }
        }
        "code" => {
            // a script the planner wrote and checked (rules + the model's audit; risky ones were confirmed above)
            let secs = op.get("timeout").and_then(Value::as_u64).unwrap_or(120).clamp(5, 600);
            let out = guarded(a, id, seen, run_code(&s("language"), &s("code"), secs)).await?.map_err(OpsFail::Failed)?;
            let shown: String = out.chars().take(900).collect();
            if !shown.trim().is_empty() {
                emit(app, "note", json!({ "say": shown }));
            }
            return Ok(Some(out));
        }
        _ => return Err(OpsFail::Failed("an unknown step in the integration".into())),
    }
    Ok(None)
}

/// Runs a script as the user, in a fresh temporary folder, without a terminal: python3 (python on Windows) or bash.
/// Output is captured (at most 6000 characters) and the script is stopped after `secs`. The folder is removed afterwards.
async fn run_code(language: &str, code: &str, secs: u64) -> Result<String, String> {
    let (prog, file) = match (language, cfg!(windows)) {
        ("python", false) => ("python3", "task.py"),
        ("python", true) => ("python", "task.py"),
        ("bash", _) => ("bash", "task.sh"),
        _ => return Err(format!("cannot run {language} scripts")),
    };
    let Some(path) = input::which(prog) else { return Err(format!("{prog} is not installed")) };
    let dir = std::env::temp_dir().join(format!("pacteus-script-{}", Utc::now().timestamp_millis()));
    tokio::fs::create_dir_all(&dir).await.map_err(|e| e.to_string())?;
    let script = dir.join(file);
    tokio::fs::write(&script, code).await.map_err(|e| e.to_string())?;
    let mut cmd = tokio::process::Command::new(path);
    cmd.arg(&script)
        .current_dir(dirs_home().unwrap_or_else(|| dir.clone()))
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .kill_on_drop(true);
    if std::env::var_os("APPIMAGE").is_some() {
        for var in ["LD_LIBRARY_PATH", "LD_PRELOAD", "APPDIR", "APPIMAGE", "PYTHONHOME", "PYTHONPATH"] {
            cmd.env_remove(var);
        }
    }
    let child = cmd.spawn().map_err(|e| format!("could not start {prog}: {e}"))?;
    let res = tokio::time::timeout(Duration::from_secs(secs), child.wait_with_output()).await;
    let _ = tokio::fs::remove_dir_all(&dir).await;
    let out = match res {
        Err(_) => return Err(format!("the script was stopped after {secs} seconds")),
        Ok(Err(e)) => return Err(e.to_string()),
        Ok(Ok(o)) => o,
    };
    let mut text = String::from_utf8_lossy(&out.stdout).to_string();
    let err = String::from_utf8_lossy(&out.stderr);
    if !err.trim().is_empty() {
        text.push_str(&format!("\n[errors]\n{}", err.trim()));
    }
    let text: String = text.chars().take(6000).collect();
    if out.status.success() {
        Ok(if text.trim().is_empty() { "finished (no output)".into() } else { text })
    } else {
        Err(format!("the script failed ({}): {}", out.status, text.chars().take(600).collect::<String>()))
    }
}

fn dirs_home() -> Option<PathBuf> {
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).map(PathBuf::from)
}

/// POST /api/v1/mcp/call. Returns the HTTP status with the JSON body, so that "needs your OK" (409) is told apart from a failure.
async fn post_mcp_call(server: &crate::server_config::ServerConfig, body: &Value) -> Result<(u16, Value), String> {
    let client = reqwest::Client::builder().timeout(Duration::from_secs(150)).build().map_err(|e| e.to_string())?;
    let mut req = client.post(server.url("/api/v1/mcp/call")).json(body);
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|e| e.to_string())?;
    let status = resp.status().as_u16();
    let v = resp.json::<Value>().await.unwrap_or(Value::Null);
    Ok((status, v))
}

/// Starts a program without a shell. Nothing else is inherited from the AppImage environment that could confuse it.
async fn run_program(argv: &[String], wait_secs: u64) -> Result<(), String> {
    let Some(name) = argv.first() else { return Err("nothing to run".into()) };
    let Some(path) = input::which(name) else { return Err(format!("{name} is not installed")) };
    let mut cmd = tokio::process::Command::new(path);
    cmd.args(&argv[1..]).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null());
    if std::env::var_os("APPIMAGE").is_some() {
        for var in ["LD_LIBRARY_PATH", "LD_PRELOAD", "APPDIR", "APPIMAGE", "GDK_PIXBUF_MODULE_FILE", "GIO_EXTRA_MODULES"] {
            cmd.env_remove(var);
        }
    }
    let mut child = cmd.spawn().map_err(|e| format!("could not start {name}: {e}"))?;
    match tokio::time::timeout(Duration::from_secs(wait_secs), child.wait()).await {
        Ok(Ok(status)) if !status.success() => Err(format!("{name} reported an error")),
        _ => Ok(()), // finished, or still running (a program that stays open is the normal case)
    }
}

/// True when the title of the front window contains `needle` before `timeout`; also true when no window information exists.
async fn wait_for_title(app: &AppHandle, sp: &Screenpipe, id: u64, seen: u64, needle: &str, timeout: Duration) -> Result<bool, Interrupt> {
    let a = &ctl(app).assist;
    let needle = needle.to_lowercase();
    let started = Instant::now();
    let mut any_signal = false;
    while started.elapsed() < timeout {
        let (fa, fw) = guarded(a, id, seen, screen_capture::front_window_now(sp)).await?;
        any_signal |= !(fa.is_empty() && fw.is_empty());
        if fw.to_lowercase().contains(&needle) || fa.to_lowercase().contains(&needle) {
            return Ok(true);
        }
        nap(a, id, seen, Duration::from_millis(250)).await?;
    }
    Ok(!any_signal)
}

/// Did the action have the effect the integration says it has? Passes when any one of the listed checks passes, and when
/// there is no way to tell (an action nobody can check is trusted rather than redone).
async fn verify(
    app: &AppHandle,
    sp: &Screenpipe,
    id: u64,
    seen: u64,
    expect: &Value,
    before_title: &str,
    before_screen: Option<&(i64, screen_capture::Thumb)>,
) -> Result<bool, OpsFail> {
    let a = &ctl(app).assist;
    let window_changes = expect.get("window_changes").and_then(Value::as_bool).unwrap_or(false);
    let contains = expect.get("window_contains").and_then(Value::as_str).unwrap_or("").to_lowercase();
    let screen_changes = expect.get("screen_changes").and_then(Value::as_bool).unwrap_or(false);
    let ignore = own_areas(app, None);
    let (mut have_title, mut have_screen) = (false, before_screen.is_some() && screen_changes);
    let mut seen_frame = before_screen.map(|b| b.0).unwrap_or(-1);
    let started = Instant::now();
    while started.elapsed() < Duration::from_millis(4500) {
        nap(a, id, seen, Duration::from_millis(450)).await?;
        if window_changes || !contains.is_empty() {
            let (_fa, fw) = guarded(a, id, seen, screen_capture::front_window_now(sp)).await?;
            if !fw.is_empty() {
                have_title = true;
                if window_changes && fw != before_title && !before_title.is_empty() {
                    return Ok(true);
                }
                if !contains.is_empty() && fw.to_lowercase().contains(&contains) {
                    return Ok(true);
                }
            }
        }
        if let (true, Some((_, base))) = (screen_changes, before_screen) {
            if let Ok(Ok(true)) = guarded(a, id, seen, screen_changed(sp, base, &mut seen_frame, &ignore)).await {
                return Ok(true);
            }
        }
    }
    have_screen &= sp.latest().await.is_ok();
    // Nothing could be observed (no window information, no recording): trust the action.
    Ok(!have_title && !have_screen)
}

// ------------------------------------------------------------------------------------------------ looking at the screen
struct StepErr {
    msg: String,
    /// A problem that repeating cannot fix: a missing key, a private app, an old server.
    fatal: bool,
}

async fn vision_loop(app: &AppHandle, server: &crate::server_config::ServerConfig, goal: &str, speak: bool, id: u64, st: &mut RunState, sp: &Screenpipe) -> End {
    let state = ctl(app);
    let a = &state.assist;
    st.prev = None;
    loop {
        if let Some(why) = interrupted(a, id, st.seen) {
            return end_for(app, st, why);
        }
        if st.steps >= HARD_STEP_CAP {
            return End::Done("This has taken a very long time, so I stopped. Tell me what to do next.".into());
        }
        if a.pinned.swap(false, Ordering::SeqCst) {
            // The pointer from the last answer would be in the picture, and the model would see it. Take it away first.
            if let Some(ov) = a.overlay.lock().unwrap().as_mut() {
                ov.send(&json!({ "cmd": "hide" }));
            }
            st.last_action = Some(Utc::now());
            if let Err(i) = nap(a, id, st.seen, Duration::from_millis(250)).await {
                return end_for(app, st, i);
            }
        }
        emit(app, "looking", json!({}));
        let wait = if st.last_action.is_some() { Duration::from_millis(3500) } else { Duration::ZERO };
        let geo = geometry(app).await;
        let source_pref = std::env::var("PACTEUS_SCREEN_SOURCE").unwrap_or_else(|_| "auto".into());
        let grabbed = match guarded(a, id, st.seen, screen_capture::grab(sp, &source_pref, st.last_action, wait, &geo)).await {
            Err(i) => return end_for(app, st, i),
            Ok(Err(e)) => return End::Failed(e),
            Ok(Ok(g)) => g,
        };
        if let (Some(why), false) = (&grabbed.fallback_reason, st.told_fallback) {
            st.told_fallback = true;
            emit(app, "note", json!({ "say": format!("{why} Using my own screenshots instead (no element hints, a little less exact).") }));
        }
        let frame = grabbed.frame;
        if crate::collector_agent::is_denied(&st.private, &frame.app, &frame.window, "") {
            // Nothing leaves this computer: the screenshot is dropped here.
            return End::Failed(format!("I won't look at {}: it is on your private-apps list.", if frame.app.is_empty() { "this window" } else { &frame.app }));
        }

        // Did the last click or keystroke do anything? Only judged when this picture was taken after it.
        let now_thumb = screen_capture::thumb(&frame.jpeg);
        if let (Some((before, at, what)), Some(now)) = (st.prev.take(), now_thumb.as_ref()) {
            if frame.ts > at && screen_capture::identical(&before, now, &own_areas(app, None)) {
                if let Some(h) = st.history.last_mut() {
                    h["result"] = json!("the screen did not change");
                }
                if let Err(end) = note_failure(app, &format!("the {what} did not change anything on the screen")) {
                    return end;
                }
            } else {
                note_success(app);
            }
        }

        emit(app, "thinking", json!({ "source": if frame.source == screen_capture::Source::Screenpipe { "screenpipe" } else { "screenshot" } }));
        let retry = a.streak.load(Ordering::SeqCst);
        let reply = match guarded(a, id, st.seen, request_step(server, goal, &frame, &st.history, st.steps, retry, st.task_control.as_deref())).await {
            Err(i) => return end_for(app, st, i),
            Ok(Err(e)) => {
                if e.fatal {
                    return End::Failed(e.msg);
                }
                st.same_error = if st.last_error == e.msg { st.same_error + 1 } else { 1 };
                st.last_error = e.msg.clone();
                if st.same_error >= SAME_ERROR_LIMIT {
                    return End::Failed(e.msg);
                }
                if let Err(end) = note_failure(app, &e.msg) {
                    return end;
                }
                if let Err(i) = nap(a, id, st.seen, Duration::from_millis(700)).await {
                    return end_for(app, st, i);
                }
                continue;
            }
            Ok(Ok(r)) => r,
        };
        st.steps += 1;
        st.last_error.clear();
        st.same_error = 0;
        if let Some(problem) = reply.get("problem").and_then(Value::as_str).filter(|p| !p.is_empty()) {
            st.steps -= 1;
            if let Err(end) = note_failure(app, &format!("the model's answer was unusable ({problem})")) {
                return end;
            }
            continue;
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
        let tag = a.retry_label();
        if !st.shown_note {
            st.shown_note = true;
            if let Some(why) = reply.get("why").and_then(Value::as_str).filter(|w| !w.is_empty()) {
                emit(app, "note", json!({ "say": why }));
            }
        }
        emit(app, "step", json!({ "say": say, "label": label, "action": action, "mode": mode }));
        say_aloud(app, speak, &say);
        log_progress(app, &say);
        st.history.push(json!({ "action": action, "label": label, "say": say }));
        if st.history.len() > 40 {
            st.history.remove(0);
        }

        // A point the server asked for, or one we fall back to when we cannot act.
        let acting = matches!(action.as_str(), "click" | "double_click" | "right_click" | "type" | "key" | "scroll");
        if acting && !st.may_act {
            // should not happen (the server only says "do" with permission) but never act without it
            if let (Some(x), Some(y)) = (x, y) {
                overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": tag }));
            }
            return End::Done(say);
        }

        match action.as_str() {
            "done" => return End::Done(if say.is_empty() { "Done.".into() } else { say }),
            "ask" => return End::Asked(if say.is_empty() { "What should I do here?".into() } else { say }),
            "wait" => {
                if let Err(i) = nap(a, id, st.seen, Duration::from_millis(1500)).await {
                    return end_for(app, st, i);
                }
                st.last_action = Some(Utc::now());
            }
            "point" | "tell" => {
                match (x, y) {
                    (Some(x), Some(y)) => overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": tag })),
                    _ => overlay_send(app, json!({ "cmd": "say", "say": say, "step": tag })),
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
                    emit(app, "waiting", json!({ "say": say }));
                    match wait_for_user(app, sp, &frame, (x, y), id, st.seen).await {
                        Waited::Stopped => return End::Stopped,
                        Waited::Changed => return end_for(app, st, Interrupt::Steer),
                        Waited::TimedOut => return End::Done("I'll stop here. Press the hotkey to ask again.".into()),
                        Waited::Moved => {}
                    }
                } else if let Err(i) = nap(a, id, st.seen, Duration::from_millis(1400)).await {
                    return end_for(app, st, i);
                }
                st.last_action = Some(Utc::now());
            }
            _ => {
                // click / double_click / right_click / type / key / scroll
                if let (Some(x), Some(y)) = (x, y) {
                    overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": tag }));
                    if let Err(i) = nap(a, id, st.seen, Duration::from_millis(overlay::glide_ms(900.0) as u64 + 150)).await {
                        return end_for(app, st, i);
                    }
                } else {
                    overlay_send(app, json!({ "cmd": "say", "say": say, "step": tag }));
                }
                if needs_ok {
                    match ask_to_confirm(app, &action, &label, &text, &key, &say, id, st.seen).await {
                        YES => {}
                        CHANGED => return end_for(app, st, Interrupt::Steer),
                        _ => {
                            return match interrupted(a, id, st.seen) {
                                Some(i) => end_for(app, st, i),
                                None => End::Declined,
                            }
                        }
                    }
                }
                if let Some(why) = interrupted(a, id, st.seen) {
                    return end_for(app, st, why);
                }
                let before = now_thumb;
                if let Err(e) = perform(app, &action, x, y, &text, &key).await {
                    // Cannot control the desktop (declined dialog, no portal…): keep helping by pointing.
                    emit(app, "note", json!({ "say": format!("{e} I'll point things out instead.") }));
                    if let (Some(x), Some(y)) = (x, y) {
                        overlay_send(app, json!({ "cmd": "point", "x": x, "y": y, "label": label, "say": say, "step": tag }));
                    }
                    return End::Failed(e);
                }
                overlay_send(app, json!({ "cmd": "click" }));
                let at = Utc::now();
                st.last_action = Some(at);
                if let Some(b) = before {
                    st.prev = Some((b, at, match action.as_str() { "type" => "typing", "key" => "key press", "scroll" => "scroll", _ => "click" }.to_string()));
                }
            }
        }
    }
}

async fn request_step(
    server: &crate::server_config::ServerConfig,
    goal: &str,
    frame: &Frame,
    history: &[Value],
    step: usize,
    retry: u32,
    task_control: Option<&str>,
) -> Result<Value, StepErr> {
    let body = json!({
        "control_for_task": task_control,
        "goal": goal,
        "image_b64": base64::engine::general_purpose::STANDARD.encode(&frame.jpeg),
        "mime": "image/jpeg",
        "width": frame.width,
        "height": frame.height,
        "elements": frame.elements,
        "history": history,
        "step": step,
        "retry": retry,
        "app": frame.app,
        "window": frame.window,
    });
    let transient = |msg: &str| StepErr { msg: msg.to_string(), fatal: false };
    let client = reqwest::Client::builder().timeout(Duration::from_secs(200)).build().map_err(|e| transient(&e.to_string()))?;
    let mut req = client.post(server.url("/api/v1/screen/step")).json(&body);
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|_| transient("I can't reach the Pacteus server."))?;
    if !resp.status().is_success() {
        let code = resp.status().as_u16();
        let msg = crate::voice::error_text(resp, "The screen assistant failed").await;
        // 5xx and 502 (the model server was slow or answered badly) may pass; a missing key, a refusal or a bad request will not
        return Err(StepErr { msg, fatal: matches!(code, 400 | 401 | 403 | 404 | 412 | 422) });
    }
    resp.json::<Value>().await.map_err(|_| transient("The server sent something unexpected."))
}

enum Waited {
    Moved,
    Stopped,
    /// A message changed the task while Pacteus was waiting for you.
    Changed,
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
async fn wait_for_user(app: &AppHandle, sp: &Screenpipe, shown: &Frame, target: (Option<f64>, Option<f64>), id: u64, seen_steer: u64) -> Waited {
    let a = &ctl(app).assist;
    a.next.store(false, Ordering::SeqCst);
    let started = Instant::now();
    let mut since_poll = Duration::ZERO;
    let baseline = screen_capture::thumb(&shown.jpeg);
    let ignore = own_areas(app, target.0.zip(target.1));
    let mut seen = shown.frame_id;
    loop {
        match interrupted(a, id, seen_steer) {
            Some(Interrupt::Stop) => return Waited::Stopped,
            Some(Interrupt::Steer) => return Waited::Changed,
            None => {}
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

async fn ask_to_confirm(app: &AppHandle, action: &str, label: &str, text: &str, key: &str, say: &str, id: u64, seen: u64) -> u8 {
    let a = &ctl(app).assist;
    a.confirm.store(PENDING, Ordering::SeqCst);
    emit(app, "confirm", json!({ "say": say, "action": action, "label": label, "text": text, "key": key }));
    let started = Instant::now();
    loop {
        let v = a.confirm.load(Ordering::SeqCst);
        if v != PENDING {
            return v;
        }
        match interrupted(a, id, seen) {
            Some(Interrupt::Steer) => return CHANGED,
            Some(Interrupt::Stop) => return NO,
            None => {}
        }
        if started.elapsed() > CONFIRM_TIMEOUT {
            return NO;
        }
        tokio::time::sleep(Duration::from_millis(60)).await;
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

    #[tokio::test]
    async fn scripts_run_capture_output_and_time_out() {
        if input::which("python3").is_none() || input::which("bash").is_none() {
            return;
        }
        let out = run_code("python", "print(6 * 7)", 20).await.unwrap();
        assert_eq!(out.trim(), "42");
        let out = run_code("bash", "echo hi; echo oops >&2", 20).await.unwrap();
        assert!(out.contains("hi") && out.contains("[errors]") && out.contains("oops"));
        let err = run_code("python", "import sys; sys.exit(3)", 20).await.unwrap_err();
        assert!(err.contains("failed"));
        let err = run_code("bash", "sleep 5", 1).await.unwrap_err();
        assert!(err.contains("stopped after 1 seconds"));
        assert!(run_code("ruby", "puts 1", 5).await.is_err());
    }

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
    fn stop_words_are_understood_without_the_server() {
        for t in ["stop", "Stop!", "ok stop", "please cancel that", "never mind", "Hold on", "stop it now", "pacteus stop"] {
            assert!(is_stop_command(t), "{t}");
        }
        for t in ["stop at the second tab", "open youtube", "don't stop the music", "then search for cats", ""] {
            assert!(!is_stop_command(t), "{t}");
        }
    }

    #[test]
    fn retry_label_shows_only_while_failing() {
        let c = AssistController::new(AssistSettings::default());
        c.max_retries.store(10, Ordering::SeqCst);
        assert_eq!(c.retry_label(), "");
        c.streak.store(1, Ordering::SeqCst);
        c.retries.store(1, Ordering::SeqCst);
        assert_eq!(c.retry_label(), "Retrying (1/10)");
        c.streak.store(0, Ordering::SeqCst);
        assert_eq!(c.retry_label(), "");
    }

    #[test]
    fn controller_starts_idle() {
        let c = AssistController::new(AssistSettings::default());
        assert_eq!(c.phase(), Phase::Idle);
        assert!(!c.cancelled());
    }
}

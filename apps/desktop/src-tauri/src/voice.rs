//! Voice input: a hotkey (or `pacteus --voice-toggle`) starts the microphone, the recording is sent to the server for
//! speech-to-text, and the transcript is sent to the assistant as a normal chat message.
//!
//! The app records the microphone itself (cpal), so no browser microphone permission is involved. Nothing is captured
//! unless a recording was started by the user, the stream is closed as soon as it stops, and audio is only ever sent to
//! the configured Pacteus server. Progress is broadcast to every window as the `voice-state` event.

use crate::AppState;
use cpal::traits::{DeviceTrait, StreamTrait};
use cpal::{FromSample, SizedSample};
use pacteus_core::state::{AppWindowState, WindowInput};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU8, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager};

pub const DEFAULT_HOTKEY: &str = "Ctrl+Alt+Space";
const TARGET_RATE: u32 = 16_000;
const NO_SPEECH_TIMEOUT: Duration = Duration::from_secs(8);
const MIN_SPEECH_MS: u32 = 200;

// ------------------------------------------------------------------------------------------------ settings file
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct VoiceSettings {
    pub enabled: bool,
    pub hotkey: String,
    /// Microphone to record from; "" = the system default.
    #[serde(default)]
    pub input_device: String,
    /// Speakers for spoken replies; "" = the system default.
    #[serde(default)]
    pub output_device: String,
}

impl Default for VoiceSettings {
    fn default() -> Self {
        Self { enabled: true, hotkey: DEFAULT_HOTKEY.to_string(), input_device: String::new(), output_device: String::new() }
    }
}

// ------------------------------------------------------------------------------------------------ audio devices
#[derive(Clone, Debug, Default, Serialize, PartialEq, Eq)]
pub struct AudioDevices {
    pub inputs: Vec<String>,
    pub outputs: Vec<String>,
    pub default_input: Option<String>,
    pub default_output: Option<String>,
}

/// Names of the microphones and speakers this computer offers. Devices that cannot be opened are left out, and the
/// system's own default and sound-server entries come first.
pub fn list_audio_devices() -> AudioDevices {
    use cpal::traits::{DeviceTrait, HostTrait};
    let host = cpal::default_host();
    let tidy = |mut names: Vec<String>| {
        names.sort_by_key(|n| {
            let l = n.to_lowercase();
            (!(l == "default" || l == "pipewire" || l == "pulse"), l)
        });
        names.dedup();
        names
    };
    let inputs = host
        .input_devices()
        .map(|d| d.filter(|d| d.default_input_config().is_ok()).filter_map(|d| d.name().ok()).collect::<Vec<_>>())
        .unwrap_or_default();
    let outputs = host
        .output_devices()
        .map(|d| d.filter(|d| d.default_output_config().is_ok()).filter_map(|d| d.name().ok()).collect::<Vec<_>>())
        .unwrap_or_default();
    AudioDevices {
        inputs: tidy(inputs),
        outputs: tidy(outputs),
        default_input: host.default_input_device().and_then(|d| d.name().ok()),
        default_output: host.default_output_device().and_then(|d| d.name().ok()),
    }
}

/// The chosen microphone, or the default when none is chosen or the chosen one is not plugged in any more.
pub fn pick_input(host: &cpal::Host, name: &str) -> Option<cpal::Device> {
    use cpal::traits::{DeviceTrait, HostTrait};
    if !name.is_empty() {
        if let Some(d) = host.input_devices().ok().and_then(|mut it| it.find(|d| d.name().map_or(false, |n| n == name))) {
            return Some(d);
        }
    }
    host.default_input_device()
}

/// The chosen speakers, or the default when none is chosen or the chosen one is gone.
pub fn pick_output(host: &cpal::Host, name: &str) -> Option<cpal::Device> {
    use cpal::traits::{DeviceTrait, HostTrait};
    if !name.is_empty() {
        if let Some(d) = host.output_devices().ok().and_then(|mut it| it.find(|d| d.name().map_or(false, |n| n == name))) {
            return Some(d);
        }
    }
    host.default_output_device()
}

pub fn settings_path(cfg_root: &Path) -> PathBuf {
    cfg_root.join("pacteus").join("voice.json")
}

pub fn load_settings(path: &Path) -> VoiceSettings {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_default()
}

pub fn save_settings(path: &Path, s: &VoiceSettings) -> std::io::Result<()> {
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
    Listening,
    Transcribing,
    Sending,
}

/// How a running recording should end.
const RUN: u8 = 0;
const STOP: u8 = 1; // finish, transcribe and send
const CANCEL: u8 = 2; // throw the audio away

pub struct VoiceController {
    phase: Mutex<Phase>,
    stop: Arc<AtomicU8>,
    silence_ms: Arc<AtomicU32>,
    max_ms: Arc<AtomicU32>,
    pub settings: Mutex<VoiceSettings>,
    pub hotkey_error: Mutex<Option<String>>,
    pub hotkey_id: AtomicU32,
    pub registered: Mutex<Option<tauri_plugin_global_shortcut::Shortcut>>,
}

impl VoiceController {
    pub fn new(settings: VoiceSettings) -> Self {
        Self {
            phase: Mutex::new(Phase::Idle),
            stop: Arc::new(AtomicU8::new(RUN)),
            silence_ms: Arc::new(AtomicU32::new(1800)),
            max_ms: Arc::new(AtomicU32::new(60_000)),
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

    /// Idle -> Listening atomically; false if something is already in progress.
    fn try_begin(&self) -> bool {
        let mut p = self.phase.lock().unwrap();
        if *p != Phase::Idle {
            return false;
        }
        *p = Phase::Listening;
        self.stop.store(RUN, Ordering::SeqCst);
        true
    }
}

fn emit(app: &AppHandle, phase: &str, extra: serde_json::Value) {
    let mut payload = json!({ "phase": phase });
    if let (Some(o), Some(e)) = (payload.as_object_mut(), extra.as_object()) {
        for (k, v) in e {
            o.insert(k.clone(), v.clone());
        }
    }
    let _ = app.emit("voice-state", payload);
}

/// Hotkey / tray / button entry point: start when idle, finish when listening, ignored while busy.
pub fn toggle(app: &AppHandle) {
    let ctl = &app.state::<AppState>().voice;
    match ctl.phase() {
        Phase::Idle => start(app),
        Phase::Listening => {
            ctl.stop.store(STOP, Ordering::SeqCst);
        }
        _ => {}
    }
}

pub fn stop(app: &AppHandle) {
    let ctl = &app.state::<AppState>().voice;
    if ctl.phase() == Phase::Listening {
        ctl.stop.store(STOP, Ordering::SeqCst);
    }
}

pub fn cancel(app: &AppHandle) {
    let ctl = &app.state::<AppState>().voice;
    if ctl.phase() == Phase::Listening {
        ctl.stop.store(CANCEL, Ordering::SeqCst);
    }
}

pub fn start(app: &AppHandle) {
    let state = app.state::<AppState>();
    if !state.voice.try_begin() {
        return;
    }
    crate::speech::stop(app); // talking over it silences it
    // Make sure the floating companion is visible to show the state, unless the main window is in use
    // (it shows its own "Listening" pill and the companion must not steal the screen).
    if state.window_controller.state() != AppWindowState::MainActive {
        state.window_controller.dispatch(app, WindowInput::SummonFloating);
    }
    emit(app, "listening", json!({}));
    let app = app.clone();
    tauri::async_runtime::spawn(async move { pipeline(app).await });
}

async fn pipeline(app: AppHandle) {
    let (stop, silence, max) = {
        let c = &app.state::<AppState>().voice;
        (Arc::clone(&c.stop), Arc::clone(&c.silence_ms), Arc::clone(&c.max_ms))
    };
    let server = crate::current_server(&app);

    // The server decides the silence length and the maximum duration; fetch them while the mic is already running.
    {
        let (server, silence, max) = (server.clone(), Arc::clone(&silence), Arc::clone(&max));
        tauri::async_runtime::spawn(async move {
            if let Some(cfg) = fetch_json(&server, "/api/v1/stt/config", Duration::from_millis(1500)).await {
                if let Some(v) = cfg.get("silence_ms").and_then(|v| v.as_u64()) {
                    silence.store(v.clamp(600, 10_000) as u32, Ordering::SeqCst);
                }
                if let Some(v) = cfg.get("max_seconds").and_then(|v| v.as_u64()) {
                    max.store((v.clamp(5, 120) * 1000) as u32, Ordering::SeqCst);
                }
            }
        });
    }

    let rec = {
        let (stop, silence, max) = (Arc::clone(&stop), Arc::clone(&silence), Arc::clone(&max));
        let device = app.state::<AppState>().voice.settings.lock().unwrap().input_device.clone();
        tauri::async_runtime::spawn_blocking(move || record(&stop, &silence, &max, &device)).await
    };
    let result = match rec {
        Ok(r) => r,
        Err(_) => Err("The recording thread crashed.".to_string()),
    };

    let ctl = &app.state::<AppState>().voice;
    let outcome = match result {
        Err(msg) => Err(msg),
        Ok(rec) if stop.load(Ordering::SeqCst) == CANCEL => {
            drop(rec);
            ctl.set_phase(Phase::Idle);
            emit(&app, "cancelled", json!({}));
            return;
        }
        Ok(rec) => {
            ctl.set_phase(Phase::Transcribing);
            emit(&app, "transcribing", json!({}));
            transcribe(&server, rec.wav).await
        }
    };

    match outcome {
        Err(msg) => {
            ctl.set_phase(Phase::Idle);
            emit(&app, "error", json!({ "message": msg }));
        }
        Ok(text) if text.trim().is_empty() => {
            ctl.set_phase(Phase::Idle);
            emit(&app, "error", json!({ "message": "I didn't catch anything. Try again." }));
        }
        Ok(text) if crate::assist::wants_voice(&app) => {
            // The screen assistant is waiting for a goal: what you said is that goal, not a chat message.
            ctl.set_phase(Phase::Idle);
            emit(&app, "done", json!({ "text": text, "to": "assist" }));
            crate::assist::submit(&app, text, true);
        }
        Ok(text) => {
            ctl.set_phase(Phase::Sending);
            emit(&app, "sending", json!({ "text": text }));
            match send_chat(&server, &text).await {
                Ok(reply) => {
                    ctl.set_phase(Phase::Idle);
                    emit(&app, "done", json!({ "text": text }));
                    // You spoke to it, so it answers out loud (unless speech is switched off in Settings).
                    if !reply.trim().is_empty() && crate::speech::mode(&server).await != "off" {
                        let _ = crate::speech::speak(app.clone(), reply).await;
                    }
                }
                Err(msg) => {
                    ctl.set_phase(Phase::Idle);
                    emit(&app, "error", json!({ "message": msg, "text": text }));
                }
            }
        }
    }
}

// ------------------------------------------------------------------------------------------------ server calls
pub(crate) async fn fetch_json(
    server: &crate::server_config::ServerConfig,
    path: &str,
    timeout: Duration,
) -> Option<serde_json::Value> {
    let client = reqwest::Client::builder().timeout(timeout).build().ok()?;
    let mut req = client.get(server.url(path));
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    req.send().await.ok()?.error_for_status().ok()?.json().await.ok()
}

pub(crate) async fn error_text(resp: reqwest::Response, fallback: &str) -> String {
    let status = resp.status();
    let body = resp.text().await.unwrap_or_default();
    serde_json::from_str::<serde_json::Value>(&body)
        .ok()
        .and_then(|v| v.get("detail").and_then(|d| d.as_str()).map(str::to_owned))
        .unwrap_or_else(|| format!("{fallback} (HTTP {status})"))
}

async fn transcribe(server: &crate::server_config::ServerConfig, wav: Vec<u8>) -> Result<String, String> {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(120))
        .build()
        .map_err(|e| e.to_string())?;
    let mut req = client
        .post(server.url("/api/v1/stt/transcribe"))
        .header("Content-Type", "audio/wav")
        .body(wav);
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|_| "Can't reach the Pacteus server.".to_string())?;
    if !resp.status().is_success() {
        return Err(error_text(resp, "Transcription failed").await);
    }
    let v: serde_json::Value = resp.json().await.map_err(|_| "Unexpected reply from the server.".to_string())?;
    Ok(v.get("text").and_then(|t| t.as_str()).unwrap_or("").to_string())
}

/// Sends the message and returns the assistant's reply text ("" if the server gave none).
async fn send_chat(server: &crate::server_config::ServerConfig, text: &str) -> Result<String, String> {
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(180))
        .build()
        .map_err(|e| e.to_string())?;
    let mut req = client
        .post(server.url("/api/v1/chat/messages"))
        .json(&json!({ "conversation_id": null, "kind": "daily", "content": text, "channel": "voice" }));
    if let Some(a) = server.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await.map_err(|_| "Heard you, but can't reach the Pacteus server.".to_string())?;
    if !resp.status().is_success() {
        return Err(error_text(resp, "The assistant could not take that message").await);
    }
    let v: serde_json::Value = resp.json().await.unwrap_or_default();
    Ok(v.pointer("/assistant_message/content").and_then(|c| c.as_str()).unwrap_or("").to_string())
}

// ------------------------------------------------------------------------------------------------ recording
pub struct Recording {
    pub wav: Vec<u8>,
}

/// Converts device audio to 16 kHz mono i16 while recording, so memory stays at ~2 MB per minute, and watches the
/// signal level to know when you have stopped talking.
struct Sink {
    ratio: f64,
    phase: f64,
    acc: f32,
    n: u32,
    last: f32,
    out: Vec<i16>,
    win_sq: f32,
    win_n: u32,
    noise: f32,
    calib_windows: u32,
    speech_ms: u32,
    last_voice: Instant,
    heard: bool,
}

impl Sink {
    fn new(in_rate: u32) -> Self {
        Self {
            ratio: in_rate as f64 / TARGET_RATE as f64,
            phase: 0.0,
            acc: 0.0,
            n: 0,
            last: 0.0,
            out: Vec::with_capacity(TARGET_RATE as usize * 15),
            win_sq: 0.0,
            win_n: 0,
            noise: 0.0,
            calib_windows: 0,
            speech_ms: 0,
            last_voice: Instant::now(),
            heard: false,
        }
    }

    fn push(&mut self, s: f32) {
        self.acc += s;
        self.n += 1;
        self.phase += 1.0;
        while self.phase >= self.ratio {
            self.phase -= self.ratio;
            let v = if self.n > 0 { self.acc / self.n as f32 } else { self.last };
            self.acc = 0.0;
            self.n = 0;
            self.last = v;
            self.out.push((v.clamp(-1.0, 1.0) * 32767.0) as i16);
            self.window(v);
        }
    }

    /// 20 ms energy windows: the first few calibrate the room noise, later ones are voiced if clearly above it.
    fn window(&mut self, v: f32) {
        self.win_sq += v * v;
        self.win_n += 1;
        if self.win_n < TARGET_RATE / 50 {
            return;
        }
        let rms = (self.win_sq / self.win_n as f32).sqrt();
        self.win_sq = 0.0;
        self.win_n = 0;
        if self.calib_windows < 10 {
            self.noise = (self.noise * self.calib_windows as f32 + rms) / (self.calib_windows + 1) as f32;
            self.calib_windows += 1;
            return;
        }
        let threshold = (self.noise * 3.0).clamp(0.012, 0.06);
        if rms > threshold {
            self.speech_ms += 20;
            self.last_voice = Instant::now();
            if self.speech_ms >= MIN_SPEECH_MS {
                self.heard = true;
            }
        } else if self.noise > 0.0 {
            // slowly follow changes in background noise while nobody is talking
            self.noise = self.noise * 0.98 + rms * 0.02;
        }
    }
}

fn build_stream<T>(
    device: &cpal::Device,
    cfg: &cpal::StreamConfig,
    sink: Arc<Mutex<Sink>>,
) -> Result<cpal::Stream, cpal::BuildStreamError>
where
    T: SizedSample,
    f32: FromSample<T>,
{
    let channels = cfg.channels.max(1) as usize;
    device.build_input_stream(
        cfg,
        move |data: &[T], _| {
            let mut s = sink.lock().unwrap();
            for frame in data.chunks(channels) {
                let mut sum = 0.0f32;
                for &x in frame {
                    sum += f32::from_sample_(x);
                }
                s.push(sum / frame.len() as f32);
            }
        },
        |err| eprintln!("[voice] audio stream error: {err}"),
        None,
    )
}

fn record(stop: &AtomicU8, silence_ms: &AtomicU32, max_ms: &AtomicU32, device_name: &str) -> Result<Recording, String> {
    let host = cpal::default_host();
    let device = pick_input(&host, device_name).ok_or_else(|| "No microphone found. Check your sound settings.".to_string())?;
    let supported = device
        .default_input_config()
        .map_err(|_| "The microphone could not be opened. Is another app using it?".to_string())?;
    let format = supported.sample_format();
    let cfg: cpal::StreamConfig = supported.into();
    let sink = Arc::new(Mutex::new(Sink::new(cfg.sample_rate.0)));

    let stream = match format {
        cpal::SampleFormat::F32 => build_stream::<f32>(&device, &cfg, Arc::clone(&sink)),
        cpal::SampleFormat::I16 => build_stream::<i16>(&device, &cfg, Arc::clone(&sink)),
        cpal::SampleFormat::U16 => build_stream::<u16>(&device, &cfg, Arc::clone(&sink)),
        cpal::SampleFormat::I32 => build_stream::<i32>(&device, &cfg, Arc::clone(&sink)),
        other => return Err(format!("Unsupported microphone format ({other:?}).")),
    }
    .map_err(|_| "The microphone could not be opened. Is another app using it?".to_string())?;
    stream
        .play()
        .map_err(|_| "The microphone could not be started.".to_string())?;

    let started = Instant::now();
    let mut auto_no_speech = false;
    loop {
        std::thread::sleep(Duration::from_millis(40));
        if stop.load(Ordering::SeqCst) != RUN {
            break;
        }
        let elapsed = started.elapsed();
        if elapsed.as_millis() as u32 >= max_ms.load(Ordering::SeqCst) {
            break;
        }
        let s = sink.lock().unwrap();
        if s.heard && s.last_voice.elapsed().as_millis() as u32 >= silence_ms.load(Ordering::SeqCst) {
            break; // you finished talking
        }
        if !s.heard && elapsed >= NO_SPEECH_TIMEOUT {
            auto_no_speech = true;
            break;
        }
    }
    drop(stream); // closes the microphone right away

    let out = std::mem::take(&mut sink.lock().unwrap().out);
    if auto_no_speech {
        return Err("I didn't hear anything. Try again.".to_string());
    }
    Ok(Recording { wav: encode_wav(&out, TARGET_RATE) })
}

pub fn encode_wav(samples: &[i16], rate: u32) -> Vec<u8> {
    let data_len = (samples.len() * 2) as u32;
    let mut b = Vec::with_capacity(44 + samples.len() * 2);
    b.extend_from_slice(b"RIFF");
    b.extend_from_slice(&(36 + data_len).to_le_bytes());
    b.extend_from_slice(b"WAVEfmt ");
    b.extend_from_slice(&16u32.to_le_bytes());
    b.extend_from_slice(&1u16.to_le_bytes()); // PCM
    b.extend_from_slice(&1u16.to_le_bytes()); // mono
    b.extend_from_slice(&rate.to_le_bytes());
    b.extend_from_slice(&(rate * 2).to_le_bytes());
    b.extend_from_slice(&2u16.to_le_bytes());
    b.extend_from_slice(&16u16.to_le_bytes());
    b.extend_from_slice(b"data");
    b.extend_from_slice(&data_len.to_le_bytes());
    for s in samples {
        b.extend_from_slice(&s.to_le_bytes());
    }
    b
}

// ------------------------------------------------------------------------------------------------ external trigger
// A global hotkey is not possible on every Linux session (native Wayland forbids it). So the running app also listens on
// a private socket, and `pacteus --voice-toggle` (bind that to any key in your desktop settings) pokes it.
#[cfg(unix)]
pub fn socket_path() -> PathBuf {
    if let Some(dir) = std::env::var_os("XDG_RUNTIME_DIR").filter(|d| !d.is_empty()) {
        return PathBuf::from(dir).join("pacteus-voice.sock");
    }
    let user = std::env::var("USER").unwrap_or_else(|_| "user".into());
    std::env::temp_dir().join(format!("pacteus-{user}")).join("voice.sock")
}

#[cfg(unix)]
pub fn listen_for_triggers(app: AppHandle) {
    use std::io::Read;
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    use std::os::unix::net::UnixListener;

    let path = socket_path();
    if let Some(dir) = path.parent() {
        let _ = std::fs::DirBuilder::new().recursive(true).mode(0o700).create(dir);
    }
    let _ = std::fs::remove_file(&path); // stale socket from a previous run
    let listener = match UnixListener::bind(&path) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[voice] cannot listen on {}: {e}", path.display());
            return;
        }
    };
    let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
    std::thread::spawn(move || {
        for conn in listener.incoming() {
            let Ok(mut conn) = conn else { continue };
            let _ = conn.set_read_timeout(Some(Duration::from_millis(500)));
            let mut buf = [0u8; 32];
            let n = conn.read(&mut buf).unwrap_or(0);
            match std::str::from_utf8(&buf[..n]).unwrap_or("").trim() {
                "toggle" => toggle(&app),
                "start" => {
                    if app.state::<AppState>().voice.phase() == Phase::Idle {
                        start(&app)
                    }
                }
                "stop" => stop(&app),
                "cancel" => cancel(&app),
                "assist-toggle" => crate::assist::toggle(&app),
                "assist-start" => crate::assist::begin(&app),
                "assist-stop" => crate::assist::end_session(&app),
                _ => {}
            }
        }
    });
}

#[cfg(not(unix))]
pub fn listen_for_triggers(_app: AppHandle) {}

/// Used by `pacteus --voice-toggle` (and --voice-start / --voice-stop / --voice-cancel): tell the running app.
#[cfg(unix)]
pub fn send_trigger(cmd: &str) -> Result<(), String> {
    use std::io::Write;
    use std::os::unix::net::UnixStream;
    let path = socket_path();
    let mut s = UnixStream::connect(&path)
        .map_err(|_| format!("Pacteus is not running (nothing is listening on {}).", path.display()))?;
    s.write_all(cmd.as_bytes()).map_err(|e| e.to_string())
}

#[cfg(not(unix))]
pub fn send_trigger(_cmd: &str) -> Result<(), String> {
    Err("Use the global hotkey on this platform.".to_string())
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[test]
    fn wav_header_is_valid_16k_mono_pcm() {
        let w = encode_wav(&[0, 1, -1, 32767], 16_000);
        assert_eq!(&w[0..4], b"RIFF");
        assert_eq!(&w[8..16], b"WAVEfmt ");
        assert_eq!(u32::from_le_bytes(w[24..28].try_into().unwrap()), 16_000);
        assert_eq!(u16::from_le_bytes(w[22..24].try_into().unwrap()), 1);
        assert_eq!(u32::from_le_bytes(w[40..44].try_into().unwrap()), 8);
        assert_eq!(w.len(), 44 + 8);
    }

    #[test]
    fn sink_downsamples_to_16k() {
        let mut s = Sink::new(48_000);
        for i in 0..48_000 {
            s.push(((i as f32) / 100.0).sin() * 0.3);
        }
        assert!((s.out.len() as i64 - 16_000).abs() <= 1);
    }

    #[test]
    fn sink_hears_speech_above_the_room_noise_and_ignores_noise() {
        let mut quiet = Sink::new(16_000);
        for i in 0..16_000 * 2 {
            quiet.push(((i as f32) / 7.0).sin() * 0.004); // steady hiss
        }
        assert!(!quiet.heard);

        let mut talk = Sink::new(16_000);
        for i in 0..16_000 / 2 {
            talk.push(((i as f32) / 7.0).sin() * 0.004); // calibrate on the room noise
        }
        for i in 0..16_000 {
            talk.push(((i as f32) / 5.0).sin() * 0.25); // speech
        }
        assert!(talk.heard);
    }

    #[test]
    fn settings_round_trip_and_default() {
        let dir = std::env::temp_dir().join(format!("pacteus-voice-test-{}", std::process::id()));
        let path = dir.join("voice.json");
        assert_eq!(load_settings(&path), VoiceSettings::default());
        let s = VoiceSettings { enabled: false, hotkey: "Ctrl+Shift+V".into(), input_device: "USB Mic".into(), output_device: String::new() };
        save_settings(&path, &s).unwrap();
        assert_eq!(load_settings(&path), s);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn old_settings_files_without_devices_still_load() {
        let s: VoiceSettings = serde_json::from_str(r#"{"enabled":true,"hotkey":"Ctrl+Alt+Space"}"#).unwrap();
        assert!(s.input_device.is_empty() && s.output_device.is_empty());
    }

    #[test]
    fn listing_devices_never_panics_without_sound_hardware() {
        let d = list_audio_devices();
        assert!(d.inputs.iter().all(|n| !n.is_empty()));
    }

    #[cfg(unix)]
    #[test]
    fn trigger_without_a_running_app_explains_itself() {
        std::env::set_var("XDG_RUNTIME_DIR", std::env::temp_dir().join("pacteus-no-such-dir"));
        let err = send_trigger("toggle").unwrap_err();
        assert!(err.contains("not running"));
    }

    /// One-shot HTTP server on localhost; returns its base URL and a handle yielding the raw request it received.
    pub(crate) fn serve_bytes(
        status: &str,
        content_type: &str,
        body: Vec<u8>,
    ) -> (String, std::thread::JoinHandle<String>) {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let mut reply = format!(
            "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            body.len()
        )
        .into_bytes();
        reply.extend_from_slice(&body);
        let h = std::thread::spawn(move || {
            let (mut c, _) = listener.accept().unwrap();
            c.set_read_timeout(Some(Duration::from_millis(400))).unwrap();
            let mut got = Vec::new();
            let mut buf = [0u8; 4096];
            while let Ok(n) = c.read(&mut buf) {
                if n == 0 {
                    break;
                }
                got.extend_from_slice(&buf[..n]);
            }
            c.write_all(&reply).unwrap();
            String::from_utf8_lossy(&got).into_owned()
        });
        (base, h)
    }

    fn serve_once(status: &str, body: &str) -> (String, std::thread::JoinHandle<String>) {
        serve_bytes(status, "application/json", body.as_bytes().to_vec())
    }

    pub(crate) fn cfg(base: &str) -> crate::server_config::ServerConfig {
        crate::server_config::ServerConfig { api_base: base.to_string(), token: Some("tok123".into()) }
    }

    #[tokio::test]
    async fn transcribe_posts_the_wav_with_the_token_and_returns_text() {
        let (base, h) = serve_once("200 OK", r#"{"text":"hello world","engine":"local"}"#);
        let wav = encode_wav(&[1, 2, 3], 16_000);
        let text = transcribe(&cfg(&base), wav).await.unwrap();
        assert_eq!(text, "hello world");
        let req = h.join().unwrap();
        assert!(req.starts_with("POST /api/v1/stt/transcribe"));
        assert!(req.to_lowercase().contains("authorization: bearer tok123"));
        assert!(req.to_lowercase().contains("content-type: audio/wav"));
        assert!(req.contains("RIFF"));
    }

    #[tokio::test]
    async fn server_errors_become_the_servers_own_message() {
        let (base, _h) = serve_once("412 Precondition Failed", r#"{"detail":"The 'base' model is not downloaded yet."}"#);
        let err = transcribe(&cfg(&base), vec![0; 10]).await.unwrap_err();
        assert!(err.contains("not downloaded"));
    }

    #[tokio::test]
    async fn chat_message_is_sent_as_a_daily_chat_message() {
        let (base, h) = serve_once("200 OK", r#"{"assistant_message":{"content":"Done, I added it."}}"#);
        let reply = send_chat(&cfg(&base), "remind me to call the dentist").await.unwrap();
        assert_eq!(reply, "Done, I added it.");
        let req = h.join().unwrap();
        assert!(req.starts_with("POST /api/v1/chat/messages"));
        assert!(req.contains(r#""kind":"daily""#) && req.contains("call the dentist"));
    }

    #[tokio::test]
    async fn unreachable_server_is_a_readable_error() {
        let err = transcribe(&cfg("http://127.0.0.1:9"), vec![0; 10]).await.unwrap_err();
        assert!(err.contains("Can't reach"));
    }
}

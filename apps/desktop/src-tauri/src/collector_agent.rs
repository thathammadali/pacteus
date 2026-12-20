//! Desktop collector agent.
//!
//! ActivityWatch and Screenpipe run on this computer, but the brain (database, backend) lives on the
//! Pacteus server. The agent forwards what those tools return, *raw and unchanged*, to the server,
//! which replays it through its existing adapters (normalisation, denied apps, redaction, permission
//! gate, cursors). The agent's only own decisions are what to read and what not to send:
//!
//! 1. **First connect** – `GET /api/v1/ingest/cursor` tells us how far the server already has each
//!    collector; we backfill everything newer (REST `POST /api/v1/ingest/raw`).
//! 2. **Live** – a WebSocket (`/api/v1/ingest/ws`) carries a batch every few seconds and gets an ack.
//! 3. **Fallback** – if the socket is down we keep delivering over REST and retry the socket with
//!    exponential backoff. After any reconnect the cursor is re-read so nothing is skipped or doubled.

use crate::server_config::{ws_url, ServerConfig};
use chrono::{DateTime, Duration as ChronoDuration, SecondsFormat, Utc};
use futures_util::{SinkExt, StreamExt};
use serde::Serialize;
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::{watch, Notify};
use tokio_tungstenite::tungstenite::Message;

const TICK: Duration = Duration::from_secs(15);
const WS_ACK_TIMEOUT: Duration = Duration::from_secs(120);
const WS_BACKOFF_START: Duration = Duration::from_secs(2);
const WS_BACKOFF_MAX: Duration = Duration::from_secs(60);
const CURSOR_REFRESH_TICKS: u64 = 20;
const LIVE_LOOKBACK_MIN: i64 = 30;
const OVERLAP_MIN: i64 = 5;
const MAX_BACKFILL_HOURS: i64 = 24;
const AW_EVENTS_PER_BUCKET: u32 = 1000;
const SP_ITEMS: u32 = 50;

type Ws = tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;

#[derive(Clone, Debug, Default, Serialize)]
pub struct AgentStatus {
    /// idle | connecting | live | rest_fallback | offline | unauthorized | paused
    pub state: String,
    pub transport: String,
    pub last_sync_at: Option<String>,
    pub last_ingested: u64,
    pub total_ingested: u64,
    pub last_error: Option<String>,
    pub activitywatch_reachable: bool,
    pub screenpipe_reachable: bool,
}

pub struct Shared {
    pub status: Mutex<AgentStatus>,
    pub wake: Notify,
    pub ticks: AtomicU64,
}

impl Shared {
    pub fn new() -> Arc<Self> {
        Arc::new(Self {
            status: Mutex::new(AgentStatus { state: "idle".into(), ..Default::default() }),
            wake: Notify::new(),
            ticks: AtomicU64::new(0),
        })
    }

    pub fn snapshot(&self) -> AgentStatus {
        self.status.lock().map(|s| s.clone()).unwrap_or_default()
    }

    fn update(&self, f: impl FnOnce(&mut AgentStatus)) {
        if let Ok(mut s) = self.status.lock() {
            f(&mut s);
        }
    }
}

/// Wakes the agent and waits (up to ~25 s) for the next completed round. Returns a human summary.
pub async fn sync_now(shared: &Shared) -> String {
    let before = shared.ticks.load(Ordering::Acquire);
    shared.wake.notify_one();
    let deadline = Instant::now() + Duration::from_secs(25);
    while Instant::now() < deadline {
        if shared.ticks.load(Ordering::Acquire) > before {
            break;
        }
        tokio::time::sleep(Duration::from_millis(150)).await;
    }
    summarize(&shared.snapshot())
}

pub fn summarize(s: &AgentStatus) -> String {
    match s.state.as_str() {
        "unauthorized" => "The server rejected the API token. Update it in the Server dialog.".into(),
        "offline" => format!("Server unreachable{}", s.last_error.as_deref().map(|e| format!(": {e}")).unwrap_or_default()),
        "paused" => "Monitoring is paused.".into(),
        "idle" | "connecting" => "Connecting to the server…".into(),
        _ if !s.activitywatch_reachable && !s.screenpipe_reachable => {
            "Connected, but ActivityWatch and Screenpipe are not running on this computer.".into()
        }
        _ => format!("Synced: {} new observation(s) ({}).", s.last_ingested, s.transport),
    }
}

// ---------------------------------------------------------------------------------------------
// Pure helpers (unit tested)
// ---------------------------------------------------------------------------------------------

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Cursors {
    pub aw: HashMap<String, DateTime<Utc>>,
    pub sp: Option<DateTime<Utc>>,
    pub aw_enabled: bool,
    pub sp_enabled: bool,
    pub sp_permitted: bool,
    pub paused: bool,
    pub denied: Vec<String>,
}

fn parse_ts(v: &Value) -> Option<DateTime<Utc>> {
    v.as_str()
        .and_then(|s| DateTime::parse_from_rfc3339(s).ok())
        .map(|d| d.with_timezone(&Utc))
}

impl Cursors {
    pub fn from_json(v: &Value) -> Self {
        let mut aw = HashMap::new();
        if let Some(map) = v.get("activitywatch").and_then(Value::as_object) {
            for (bucket, ts) in map {
                if let Some(t) = parse_ts(ts) {
                    aw.insert(bucket.clone(), t);
                }
            }
        }
        Self {
            aw,
            sp: v.get("screenpipe").and_then(parse_ts),
            aw_enabled: v.get("activitywatch_enabled").and_then(Value::as_bool).unwrap_or(true),
            sp_enabled: v.get("screenpipe_enabled").and_then(Value::as_bool).unwrap_or(false),
            sp_permitted: v.get("screenpipe_permitted").and_then(Value::as_bool).unwrap_or(false),
            paused: v.get("monitoring_paused").and_then(Value::as_bool).unwrap_or(false),
            denied: v
                .get("denied_apps")
                .and_then(Value::as_array)
                .map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_lowercase)).collect())
                .unwrap_or_default(),
        }
    }
}

pub fn is_target_bucket(id: &str, meta: &Value) -> bool {
    let ty = meta.get("type").and_then(Value::as_str).unwrap_or("");
    matches!(ty, "currentwindow" | "afkstatus" | "web.tab.current")
        || id.starts_with("aw-watcher-window")
        || id.starts_with("aw-watcher-afk")
        || id.starts_with("aw-watcher-web")
        || id.starts_with("aw-awatcher")
}

/// Same lookback rules the server adapter uses, but allowing a longer catch-up after being offline.
pub fn aw_query_start(now: DateTime<Utc>, cursor: Option<DateTime<Utc>>) -> DateTime<Utc> {
    match cursor {
        Some(c) => (c - ChronoDuration::minutes(OVERLAP_MIN)).max(now - ChronoDuration::hours(MAX_BACKFILL_HOURS)),
        None => now - ChronoDuration::minutes(LIVE_LOOKBACK_MIN),
    }
}

pub fn sp_query_start(now: DateTime<Utc>, cursor: Option<DateTime<Utc>>) -> DateTime<Utc> {
    match cursor {
        Some(c) => c.max(now - ChronoDuration::hours(MAX_BACKFILL_HOURS)),
        None => now - ChronoDuration::minutes(15),
    }
}

pub fn is_denied(denied: &[String], app: &str, title: &str, url: &str) -> bool {
    if denied.is_empty() {
        return false;
    }
    let hay = format!("{app} {title} {url}").to_lowercase();
    denied.iter().any(|d| !d.is_empty() && hay.contains(d.as_str()))
}

fn s<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

/// Drops events from denied apps *before* they leave this computer.
pub fn filter_aw_events(events: Vec<Value>, denied: &[String]) -> Vec<Value> {
    events
        .into_iter()
        .filter(|e| {
            let data = e.get("data").cloned().unwrap_or(Value::Null);
            !is_denied(denied, s(&data, "app"), s(&data, "title"), s(&data, "url"))
        })
        .collect()
}

pub fn filter_sp_items(items: Vec<Value>, denied: &[String]) -> Vec<Value> {
    items
        .into_iter()
        .filter(|item| {
            let c = item.get("content").unwrap_or(item);
            let app = if s(c, "app_name").is_empty() { s(c, "app") } else { s(c, "app_name") };
            let title = if s(c, "window_name").is_empty() { s(c, "window_title") } else { s(c, "window_name") };
            let url = if s(c, "browser_url").is_empty() { s(c, "url") } else { s(c, "browser_url") };
            !is_denied(denied, app, title, url)
        })
        .collect()
}

fn iso(t: DateTime<Utc>) -> String {
    t.to_rfc3339_opts(SecondsFormat::Millis, true)
}

pub fn batch_message(seq: u64, device_id: &str, batch: &Value) -> Value {
    let mut m = batch.as_object().cloned().unwrap_or_default();
    m.insert("type".into(), json!("batch"));
    m.insert("seq".into(), json!(seq));
    m.insert("device_id".into(), json!(device_id));
    Value::Object(m)
}

// ---------------------------------------------------------------------------------------------
// Local collectors
// ---------------------------------------------------------------------------------------------

struct Local {
    http: reqwest::Client,
    aw_url: String,
    sp_url: String,
    sp_key: Mutex<Option<String>>,
}

impl Local {
    fn new() -> Self {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(6))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            http,
            aw_url: std::env::var("PACTEUS_ACTIVITYWATCH_URL").unwrap_or_else(|_| "http://127.0.0.1:5600".into()),
            sp_url: std::env::var("PACTEUS_SCREENPIPE_URL").unwrap_or_else(|_| "http://127.0.0.1:3030".into()),
            sp_key: Mutex::new(None),
        }
    }

    async fn collect_aw(&self, cursors: &Cursors, now: DateTime<Utc>) -> Option<Value> {
        let resp = self.http.get(format!("{}/api/0/buckets/", self.aw_url.trim_end_matches('/'))).send().await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let all: Map<String, Value> = resp.json().await.ok()?;
        let mut buckets = Map::new();
        let mut events = Map::new();
        for (id, meta) in all {
            if !is_target_bucket(&id, &meta) {
                continue;
            }
            let start = aw_query_start(now, cursors.aw.get(&id).copied());
            let got = self
                .http
                .get(format!("{}/api/0/buckets/{}/events", self.aw_url.trim_end_matches('/'), id))
                .query(&[("start", iso(start)), ("limit", AW_EVENTS_PER_BUCKET.to_string())])
                .send()
                .await;
            let list: Vec<Value> = match got {
                Ok(r) if r.status().is_success() => r.json().await.unwrap_or_default(),
                _ => Vec::new(),
            };
            events.insert(id.clone(), Value::Array(filter_aw_events(list, &cursors.denied)));
            buckets.insert(id, meta);
        }
        Some(json!({ "buckets": buckets, "events": events }))
    }

    fn resolve_sp_key(&self, force: bool) -> Option<String> {
        if let Ok(k) = std::env::var("SCREENPIPE_API_KEY") {
            if !k.trim().is_empty() {
                return Some(k.trim().to_string());
            }
        }
        let mut guard = self.sp_key.lock().ok()?;
        if !force && guard.is_some() {
            return guard.clone();
        }
        let bin = which_screenpipe()?;
        let out = std::process::Command::new(bin).args(["auth", "token"]).output().ok()?;
        if !out.status.success() {
            return None;
        }
        let text = String::from_utf8_lossy(&out.stdout);
        let key = text.lines().map(str::trim).filter(|l| !l.is_empty()).last()?.to_string();
        *guard = Some(key.clone());
        Some(key)
    }

    async fn collect_sp(&self, cursors: &Cursors, now: DateTime<Utc>) -> Option<Value> {
        let start = sp_query_start(now, cursors.sp);
        let url = format!("{}/search", self.sp_url.trim_end_matches('/'));
        let query = [
            ("content_type", "ocr".to_string()),
            ("start_time", iso(start)),
            ("limit", SP_ITEMS.to_string()),
        ];
        let mut resp = self.send_sp(&url, &query, false).await?;
        if matches!(resp.status().as_u16(), 401 | 403) {
            resp = self.send_sp(&url, &query, true).await?;
        }
        if !resp.status().is_success() {
            return None;
        }
        let body: Value = resp.json().await.ok()?;
        let items: Vec<Value> = body.get("data").and_then(Value::as_array).cloned().unwrap_or_default();
        Some(json!({ "data": filter_sp_items(items, &cursors.denied) }))
    }

    async fn send_sp(&self, url: &str, query: &[(&str, String)], refresh: bool) -> Option<reqwest::Response> {
        let mut req = self.http.get(url).query(query);
        if let Some(k) = self.resolve_sp_key(refresh) {
            req = req.bearer_auth(k);
        }
        req.send().await.ok()
    }
}

pub(crate) fn which_screenpipe() -> Option<std::path::PathBuf> {
    if let Some(paths) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&paths) {
            let cand = dir.join("screenpipe");
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    let home = dirs::home_dir()?;
    let cand = home.join(".local").join("bin").join("screenpipe");
    cand.is_file().then_some(cand)
}

// ---------------------------------------------------------------------------------------------
// Server transport
// ---------------------------------------------------------------------------------------------

#[derive(Debug)]
enum AgentError {
    Unauthorized,
    Other(String),
}

impl From<reqwest::Error> for AgentError {
    fn from(e: reqwest::Error) -> Self {
        AgentError::Other(e.to_string())
    }
}

async fn fetch_cursor(http: &reqwest::Client, cfg: &ServerConfig) -> Result<Value, AgentError> {
    let mut req = http.get(cfg.url("/api/v1/ingest/cursor"));
    if let Some(a) = cfg.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await?;
    match resp.status().as_u16() {
        401 | 403 => Err(AgentError::Unauthorized),
        200..=299 => Ok(resp.json().await?),
        code => Err(AgentError::Other(format!("server answered {code}"))),
    }
}

async fn post_batch(http: &reqwest::Client, cfg: &ServerConfig, device_id: &str, batch: &Value) -> Result<Value, AgentError> {
    let mut body = batch.as_object().cloned().unwrap_or_default();
    body.insert("device_id".into(), json!(device_id));
    let mut req = http
        .post(cfg.url("/api/v1/ingest/raw"))
        .timeout(Duration::from_secs(180))
        .json(&Value::Object(body));
    if let Some(a) = cfg.authorization() {
        req = req.header("Authorization", a);
    }
    let resp = req.send().await?;
    match resp.status().as_u16() {
        401 | 403 => Err(AgentError::Unauthorized),
        200..=299 => Ok(resp.json().await?),
        code => Err(AgentError::Other(format!("server answered {code}"))),
    }
}

async fn ws_connect(cfg: &ServerConfig) -> Result<(Ws, Value), String> {
    let url = ws_url(&cfg.api_base, "/api/v1/ingest/ws", cfg.token.as_deref());
    let (mut ws, _) = tokio::time::timeout(Duration::from_secs(10), tokio_tungstenite::connect_async(url.as_str()))
        .await
        .map_err(|_| "websocket connect timed out".to_string())?
        .map_err(|e| e.to_string())?;
    let hello = tokio::time::timeout(Duration::from_secs(10), async {
        while let Some(frame) = ws.next().await {
            match frame.map_err(|e| e.to_string())? {
                Message::Text(t) => {
                    let v: Value = serde_json::from_str(t.as_str()).map_err(|e| e.to_string())?;
                    if v.get("type").and_then(Value::as_str) == Some("hello") {
                        return Ok(v);
                    }
                }
                Message::Close(_) => return Err("closed before hello".to_string()),
                _ => {}
            }
        }
        Err("closed before hello".to_string())
    })
    .await
    .map_err(|_| "no hello from server".to_string())??;
    Ok((ws, hello))
}

async fn ws_send(ws: &mut Ws, seq: u64, device_id: &str, batch: &Value) -> Result<Value, String> {
    let msg = batch_message(seq, device_id, batch);
    ws.send(Message::Text(msg.to_string().into())).await.map_err(|e| e.to_string())?;
    tokio::time::timeout(WS_ACK_TIMEOUT, async {
        while let Some(frame) = ws.next().await {
            match frame.map_err(|e| e.to_string())? {
                Message::Text(t) => {
                    let v: Value = serde_json::from_str(t.as_str()).map_err(|e| e.to_string())?;
                    if v.get("seq").and_then(Value::as_u64) != Some(seq) {
                        continue;
                    }
                    match v.get("type").and_then(Value::as_str) {
                        Some("ack") => return Ok(v),
                        Some("error") => return Err(format!("server error: {}", s(&v, "detail"))),
                        _ => {}
                    }
                }
                Message::Ping(p) => {
                    let _ = ws.send(Message::Pong(p)).await;
                }
                Message::Close(_) => return Err("socket closed".to_string()),
                _ => {}
            }
        }
        Err("socket closed".to_string())
    })
    .await
    .map_err(|_| "timed out waiting for ack".to_string())?
}

// ---------------------------------------------------------------------------------------------
// Session loop
// ---------------------------------------------------------------------------------------------

fn device_id() -> String {
    std::env::var("HOSTNAME")
        .ok()
        .filter(|h| !h.is_empty())
        .or_else(|| std::fs::read_to_string("/etc/hostname").ok().map(|h| h.trim().to_string()).filter(|h| !h.is_empty()))
        .unwrap_or_else(|| "desktop".to_string())
}

enum Delivery {
    Done(Value, &'static str),
    Unauthorized,
    Failed(String),
}

async fn session(cfg: ServerConfig, shared: Arc<Shared>) {
    let http = reqwest::Client::builder()
        .timeout(Duration::from_secs(20))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new());
    let local = Local::new();
    let device = device_id();
    let mut cursors: Option<Cursors> = None;
    let mut ws: Option<Ws> = None;
    let mut ws_retry_at = Instant::now();
    let mut ws_backoff = WS_BACKOFF_START;
    let mut seq: u64 = 0;
    let mut tick: u64 = 0;
    let mut net_backoff = Duration::from_secs(2);

    shared.update(|st| st.state = "connecting".into());

    loop {
        // (1) cursor: first connect, periodically, and after any failure.
        if cursors.is_none() || tick % CURSOR_REFRESH_TICKS == 0 {
            match fetch_cursor(&http, &cfg).await {
                Ok(v) => {
                    cursors = Some(Cursors::from_json(&v));
                    net_backoff = Duration::from_secs(2);
                }
                Err(AgentError::Unauthorized) => {
                    shared.update(|st| {
                        st.state = "unauthorized".into();
                        st.last_error = Some("token rejected".into());
                    });
                    shared.ticks.fetch_add(1, Ordering::AcqRel);
                    std::future::pending::<()>().await; // wait until the config changes (task is aborted)
                }
                Err(AgentError::Other(e)) => {
                    shared.update(|st| {
                        st.state = "offline".into();
                        st.last_error = Some(e);
                    });
                    shared.ticks.fetch_add(1, Ordering::AcqRel);
                    ws = None;
                    cursors = None;
                    tokio::select! {
                        _ = tokio::time::sleep(net_backoff) => {},
                        _ = shared.wake.notified() => {},
                    }
                    net_backoff = (net_backoff * 2).min(Duration::from_secs(60));
                    continue;
                }
            }
        }
        let cur = cursors.clone().unwrap_or_default();

        // (2) websocket, with backoff; REST carries the data while it is down.
        if ws.is_none() && Instant::now() >= ws_retry_at {
            match ws_connect(&cfg).await {
                Ok((sock, hello)) => {
                    if let Some(c) = hello.get("cursors") {
                        cursors = Some(Cursors::from_json(c)); // re-sync from the server's cursor after a reconnect
                    }
                    ws = Some(sock);
                    ws_backoff = WS_BACKOFF_START;
                }
                Err(e) => {
                    eprintln!("[pacteus-agent] websocket unavailable: {e}");
                    ws_retry_at = Instant::now() + ws_backoff;
                    ws_backoff = (ws_backoff * 2).min(WS_BACKOFF_MAX);
                }
            }
        }
        let cur = if ws.is_some() { cursors.clone().unwrap_or(cur) } else { cur };

        // (3) collect + deliver
        if cur.paused {
            shared.update(|st| st.state = "paused".into());
        } else {
            let now = Utc::now();
            let mut batch = Map::new();
            let mut aw_up = false;
            let mut sp_up = false;
            if cur.aw_enabled {
                if let Some(aw) = local.collect_aw(&cur, now).await {
                    aw_up = true;
                    batch.insert("activitywatch".into(), aw);
                }
            }
            // Screen OCR only leaves this computer when the server says the user enabled AND granted it.
            if cur.sp_enabled && cur.sp_permitted {
                if let Some(sp) = local.collect_sp(&cur, now).await {
                    sp_up = true;
                    batch.insert("screenpipe".into(), sp);
                }
            }
            shared.update(|st| {
                st.activitywatch_reachable = aw_up;
                st.screenpipe_reachable = sp_up;
            });
            if !batch.is_empty() {
                seq += 1;
                let payload = Value::Object(batch);
                let delivery = deliver(&http, &cfg, &device, &payload, seq, &mut ws, &mut ws_retry_at, &mut ws_backoff).await;
                match delivery {
                    Delivery::Done(result, transport) => {
                        let n = result.get("ingested").and_then(Value::as_u64).unwrap_or(0);
                        if let Some(c) = result.get("cursors") {
                            cursors = Some(Cursors::from_json(c));
                        }
                        shared.update(|st| {
                            st.state = if transport == "websocket" { "live".into() } else { "rest_fallback".into() };
                            st.transport = transport.into();
                            st.last_ingested = n;
                            st.total_ingested += n;
                            st.last_sync_at = Some(iso(Utc::now()));
                            st.last_error = None;
                        });
                    }
                    Delivery::Unauthorized => {
                        shared.update(|st| {
                            st.state = "unauthorized".into();
                            st.last_error = Some("token rejected".into());
                        });
                        shared.ticks.fetch_add(1, Ordering::AcqRel);
                        std::future::pending::<()>().await;
                    }
                    Delivery::Failed(e) => {
                        cursors = None; // re-read the server cursor before the next attempt
                        shared.update(|st| {
                            st.state = "offline".into();
                            st.last_error = Some(e);
                        });
                    }
                }
            } else {
                shared.update(|st| {
                    if st.state == "idle" || st.state == "connecting" || st.state == "paused" {
                        st.state = if ws.is_some() { "live".into() } else { "rest_fallback".into() };
                        st.transport = if ws.is_some() { "websocket".into() } else { "rest".into() };
                    }
                });
            }
        }

        shared.ticks.fetch_add(1, Ordering::AcqRel);
        tick += 1;
        tokio::select! {
            _ = tokio::time::sleep(TICK) => {},
            _ = shared.wake.notified() => {},
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn deliver(
    http: &reqwest::Client,
    cfg: &ServerConfig,
    device: &str,
    payload: &Value,
    seq: u64,
    ws: &mut Option<Ws>,
    ws_retry_at: &mut Instant,
    ws_backoff: &mut Duration,
) -> Delivery {
    if let Some(sock) = ws.as_mut() {
        match ws_send(sock, seq, device, payload).await {
            Ok(ack) => return Delivery::Done(ack, "websocket"),
            Err(e) => {
                eprintln!("[pacteus-agent] websocket delivery failed ({e}); falling back to REST");
                *ws = None;
                *ws_retry_at = Instant::now() + *ws_backoff;
                *ws_backoff = (*ws_backoff * 2).min(WS_BACKOFF_MAX);
            }
        }
    }
    match post_batch(http, cfg, device, payload).await {
        Ok(v) => Delivery::Done(v, "rest"),
        Err(AgentError::Unauthorized) => Delivery::Unauthorized,
        Err(AgentError::Other(e)) => Delivery::Failed(e),
    }
}

/// Runs for the life of the app; restarts its session whenever the server config changes.
pub async fn run(mut cfg_rx: watch::Receiver<ServerConfig>, shared: Arc<Shared>) {
    loop {
        let cfg = cfg_rx.borrow_and_update().clone();
        if cfg.api_base.is_empty() {
            if cfg_rx.changed().await.is_err() {
                return;
            }
            continue;
        }
        tokio::select! {
            _ = session(cfg, shared.clone()) => {},
            changed = cfg_rx.changed() => {
                if changed.is_err() { return; }
                shared.update(|st| *st = AgentStatus { state: "connecting".into(), ..Default::default() });
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn t(s: &str) -> DateTime<Utc> {
        DateTime::parse_from_rfc3339(s).unwrap().with_timezone(&Utc)
    }

    #[test]
    fn picks_collector_buckets_like_the_server_adapter() {
        assert!(is_target_bucket("aw-watcher-window_host", &json!({})));
        assert!(is_target_bucket("custom", &json!({"type": "afkstatus"})));
        assert!(is_target_bucket("aw-awatcher", &json!({})));
        assert!(!is_target_bucket("aw-stopwatch", &json!({"type": "general"})));
    }

    #[test]
    fn query_start_catches_up_but_never_beyond_a_day() {
        let now = t("2026-12-19T12:00:00Z");
        assert_eq!(aw_query_start(now, None), t("2026-12-19T11:30:00Z"));
        assert_eq!(aw_query_start(now, Some(t("2026-12-19T09:00:00Z"))), t("2026-12-19T08:55:00Z"));
        assert_eq!(aw_query_start(now, Some(t("2026-12-10T09:00:00Z"))), t("2026-12-18T12:00:00Z"));
        assert_eq!(sp_query_start(now, Some(t("2026-12-19T11:59:00Z"))), t("2026-12-19T11:59:00Z"));
        assert_eq!(sp_query_start(now, None), t("2026-12-19T11:45:00Z"));
    }

    #[test]
    fn denied_apps_never_leave_the_machine() {
        let denied = vec!["1password".to_string(), "private browsing".to_string()];
        let events = vec![
            json!({"id": 1, "data": {"app": "1Password", "title": "Vault"}}),
            json!({"id": 2, "data": {"app": "firefox", "title": "News — Private Browsing"}}),
            json!({"id": 3, "data": {"app": "firefox", "title": "Docs"}}),
            json!({"id": 4, "data": {"status": "afk"}}),
        ];
        let kept: Vec<u64> = filter_aw_events(events, &denied).iter().map(|e| e["id"].as_u64().unwrap()).collect();
        assert_eq!(kept, vec![3, 4]);

        let items = vec![
            json!({"content": {"app_name": "KeePassXC", "window_name": "db", "text": "x"}}),
            json!({"content": {"app_name": "kitty", "window_name": "notes", "text": "y"}}),
        ];
        let kept = filter_sp_items(items, &["keepassxc".to_string()]);
        assert_eq!(kept.len(), 1);
        assert_eq!(kept[0]["content"]["app_name"], "kitty");
    }

    #[test]
    fn parses_server_cursors() {
        let c = Cursors::from_json(&json!({
            "activitywatch": {"aw-watcher-window_h": "2026-12-19T11:00:00.123456+00:00", "bad": null},
            "screenpipe": null,
            "activitywatch_enabled": true,
            "screenpipe_enabled": true,
            "screenpipe_permitted": false,
            "monitoring_paused": false,
            "denied_apps": ["1Password"]
        }));
        assert_eq!(c.aw.len(), 1);
        assert!(c.sp.is_none() && c.sp_enabled && !c.sp_permitted);
        assert_eq!(c.denied, vec!["1password".to_string()]);
    }

    #[test]
    fn batch_messages_carry_type_seq_and_device() {
        let m = batch_message(7, "laptop", &json!({"activitywatch": {"buckets": {}, "events": {}}}));
        assert_eq!(m["type"], "batch");
        assert_eq!(m["seq"], 7);
        assert_eq!(m["device_id"], "laptop");
        assert!(m.get("activitywatch").is_some());
    }

    #[test]
    fn summaries_are_human() {
        let mut st = AgentStatus { state: "live".into(), transport: "websocket".into(), last_ingested: 3, activitywatch_reachable: true, ..Default::default() };
        assert!(summarize(&st).contains("3 new"));
        st.activitywatch_reachable = false;
        assert!(summarize(&st).contains("not running"));
        st.state = "unauthorized".into();
        assert!(summarize(&st).contains("token"));
    }
}

/// End-to-end check against a *running* Pacteus server and a (fake) ActivityWatch on :5600.
/// `PACTEUS_TEST_SERVER=http://127.0.0.1:18420 PACTEUS_TEST_TOKEN=… cargo test --lib -- --ignored --test-threads=1`
/// (set `PACTEUS_TEST_EXPECT_BACKFILL=1` against a fresh database to also assert the first-connect backfill)
#[cfg(test)]
mod live {
    use super::*;

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[ignore]
    async fn agent_streams_to_a_live_server() {
        let api_base = std::env::var("PACTEUS_TEST_SERVER").expect("PACTEUS_TEST_SERVER");
        let token = std::env::var("PACTEUS_TEST_TOKEN").ok();
        let cfg = ServerConfig { api_base, token };
        let (_tx, rx) = watch::channel(cfg);
        let shared = Shared::new();
        let handle = tokio::spawn(run(rx, shared.clone()));

        let msg = sync_now(&shared).await;
        let st = shared.snapshot();
        println!("status after first sync: {st:?} / {msg}");
        assert_eq!(st.state, "live", "{st:?}");
        assert_eq!(st.transport, "websocket");
        assert!(st.activitywatch_reachable);
        if std::env::var("PACTEUS_TEST_EXPECT_BACKFILL").as_deref() == Ok("1") {
            assert!(st.total_ingested > 0, "first connect should backfill: {st:?}");
        }

        // second round over the same socket: nothing new, no duplicates
        let before = st.total_ingested;
        sync_now(&shared).await;
        let st2 = shared.snapshot();
        assert_eq!(st2.total_ingested, before, "{st2:?}");
        handle.abort();
    }

    #[tokio::test(flavor = "multi_thread", worker_threads = 2)]
    #[ignore]
    async fn agent_reports_a_rejected_token_and_recovers_when_config_changes() {
        let api_base = std::env::var("PACTEUS_TEST_SERVER").expect("PACTEUS_TEST_SERVER");
        let good = std::env::var("PACTEUS_TEST_TOKEN").ok();
        let (tx, rx) = watch::channel(ServerConfig { api_base: api_base.clone(), token: Some("wrong".into()) });
        let shared = Shared::new();
        let handle = tokio::spawn(run(rx, shared.clone()));
        let msg = sync_now(&shared).await;
        assert_eq!(shared.snapshot().state, "unauthorized", "{msg}");

        tx.send(ServerConfig { api_base, token: good }).unwrap();
        let msg = sync_now(&shared).await;
        assert_eq!(shared.snapshot().state, "live", "{msg}");
        handle.abort();
    }
}

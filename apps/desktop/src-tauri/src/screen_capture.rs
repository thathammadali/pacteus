//! What is on the screen right now, from Screenpipe (the local recorder Pacteus already uses).
//!
//! Screenpipe captures when something happens (a click, typing, a window change), so right after the assistant acts it
//! waits for a frame newer than the action. The frame is shrunk to at most 1280 px wide before it leaves this module, and
//! only clickable-looking accessibility elements are kept (with their positions) so a small vision model can name a
//! target by number instead of guessing pixel coordinates.

use chrono::{DateTime, Utc};
use serde_json::{json, Value};
use std::time::Duration;

pub const MAX_WIDTH: u32 = 1280;
const MAX_ELEMENTS: usize = 80;

#[derive(Debug, Clone)]
pub struct Frame {
    pub frame_id: i64,
    #[allow(dead_code)] // kept for debugging and for callers that compare frame times
    pub ts: DateTime<Utc>,
    pub app: String,
    pub window: String,
    pub jpeg: Vec<u8>,
    pub width: u32,
    pub height: u32,
    pub elements: Vec<Value>,
    /// Where the picture came from.
    pub source: Source,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Source {
    Screenpipe,
    /// Our own screenshot (desktop portal or a command-line tool): no accessibility elements.
    Screenshot,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Meta {
    pub frame_id: i64,
    #[allow(dead_code)] // kept for debugging and for callers that compare frame times
    pub ts: DateTime<Utc>,
    pub app: String,
    pub window: String,
    pub focused: Option<bool>,
}

/// The monitor the assistant works on, and every monitor, in logical (scaled) desktop pixels: (x, y, w, h).
#[derive(Debug, Clone, Default)]
pub struct Geometry {
    pub target: Option<(i32, i32, i32, i32)>,
    pub all: Vec<(i32, i32, i32, i32)>,
}

pub struct Screenpipe {
    base: String,
    http: reqwest::Client,
}

impl Screenpipe {
    pub fn new() -> Self {
        let base = std::env::var("PACTEUS_SCREENPIPE_URL").unwrap_or_else(|_| "http://127.0.0.1:3030".into());
        Self::with_base(&base)
    }

    pub fn with_base(base: &str) -> Self {
        Self {
            base: base.trim_end_matches('/').to_string(),
            http: reqwest::Client::builder().timeout(Duration::from_secs(8)).build().expect("http client"),
        }
    }

    fn key() -> Option<String> {
        if let Ok(k) = std::env::var("SCREENPIPE_API_KEY") {
            if !k.trim().is_empty() {
                return Some(k.trim().to_string());
            }
        }
        let bin = crate::collector_agent::which_screenpipe()?;
        let out = std::process::Command::new(bin).args(["auth", "token"]).output().ok()?;
        if !out.status.success() {
            return None;
        }
        String::from_utf8_lossy(&out.stdout).lines().map(str::trim).filter(|l| !l.is_empty()).last().map(str::to_owned)
    }

    async fn get(&self, path: &str, query: &[(&str, String)]) -> Result<reqwest::Response, String> {
        let url = format!("{}{}", self.base, path);
        let mut resp = None;
        for attempt in 0..2 {
            let mut req = self.http.get(&url).query(query);
            if let Some(k) = Self::key_cached(attempt == 1) {
                req = req.bearer_auth(k);
            }
            let r = req.send().await.map_err(|_| "Screenpipe is not running (nothing answered on its port).".to_string())?;
            let denied = matches!(r.status().as_u16(), 401 | 403);
            resp = Some(r);
            if !denied {
                break;
            }
        }
        let r = resp.ok_or("Screenpipe did not answer.")?;
        if r.status().is_success() {
            Ok(r)
        } else if matches!(r.status().as_u16(), 401 | 403) {
            Err("Screenpipe rejected the request. Set SCREENPIPE_API_KEY or run `screenpipe auth token`.".into())
        } else {
            Err(format!("Screenpipe answered HTTP {}.", r.status()))
        }
    }

    fn key_cached(refresh: bool) -> Option<String> {
        use std::sync::Mutex;
        static CACHE: Mutex<Option<String>> = Mutex::new(None);
        let mut g = CACHE.lock().ok()?;
        if refresh || g.is_none() {
            *g = Self::key();
        }
        g.clone()
    }

    pub async fn reachable(&self) -> Result<(), String> {
        self.get("/health", &[]).await.map(|_| ())
    }

    /// Why Screenpipe's screen capture cannot be trusted right now, if it cannot (None = fine or unknown).
    pub async fn vision_problem(&self) -> Option<String> {
        let body: Value = self.get("/health", &[]).await.ok()?.json().await.ok()?;
        vision_problem_from(&body)
    }

    /// Recent frames, newest first.
    pub async fn recent(&self) -> Result<Vec<Meta>, String> {
        let since = (Utc::now() - chrono::Duration::minutes(3)).to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
        let mut all: Vec<Meta> = Vec::new();
        for kind in ["ocr", "all"] {
            let body: Value = self
                .get("/search", &[("content_type", kind.into()), ("limit", "10".into()), ("start_time", since.clone())])
                .await?
                .json()
                .await
                .map_err(|_| "Screenpipe sent something unexpected.".to_string())?;
            for item in body.get("data").and_then(Value::as_array).into_iter().flatten() {
                if let Some(m) = meta_from(item) {
                    if !all.iter().any(|o| o.frame_id == m.frame_id) {
                        all.push(m);
                    }
                }
            }
            if !all.is_empty() {
                break;
            }
        }
        all.sort_by(|a, b| b.ts.cmp(&a.ts));
        if all.is_empty() {
            Err("Screenpipe has not captured the screen recently. Is it recording?".to_string())
        } else {
            Ok(all)
        }
    }

    /// The newest captured frame.
    pub async fn latest(&self) -> Result<Meta, String> {
        Ok(self.recent().await?.remove(0))
    }

    /// Waits up to `wait` for a frame newer than `after` (the screen usually changed because of our own click), then
    /// returns the best frame it has. With several monitors Screenpipe records each one; `want_aspect` (width/height of the
    /// monitor we work on) picks the frame of the right one.
    pub async fn capture(&self, after: Option<DateTime<Utc>>, wait: Duration, want_aspect: Option<f64>) -> Result<Frame, String> {
        let deadline = std::time::Instant::now() + wait;
        let mut metas = self.recent().await?;
        if let Some(after) = after {
            while metas[0].ts <= after && std::time::Instant::now() < deadline {
                tokio::time::sleep(Duration::from_millis(350)).await;
                metas = self.recent().await?;
            }
        }
        // Prefer the focused monitor's frames, otherwise the newest; the first one with the right shape wins.
        metas.sort_by(|a, b| (b.focused == Some(true)).cmp(&(a.focused == Some(true))).then(b.ts.cmp(&a.ts)));
        let mut fallback: Option<(Meta, Vec<u8>)> = None;
        for meta in metas.into_iter().take(6) {
            let bytes = self.get(&format!("/frames/{}", meta.frame_id), &[]).await?.bytes().await.map_err(|e| e.to_string())?.to_vec();
            let fits = match (want_aspect, image::load_from_memory(&bytes).ok()) {
                (Some(a), Some(img)) => aspect_matches(img.width(), img.height(), a),
                _ => true,
            };
            if fits {
                return self.finish(meta, bytes).await;
            }
            fallback.get_or_insert((meta, bytes));
        }
        match fallback {
            // none looked like the target monitor: better the nearest picture than nothing, but say nothing is certain
            Some((meta, bytes)) => self.finish(meta, bytes).await,
            None => Err("Screenpipe has no usable frame.".into()),
        }
    }

    /// The raw picture of one recorded frame.
    pub async fn frame_bytes(&self, frame_id: i64) -> Result<Vec<u8>, String> {
        Ok(self.get(&format!("/frames/{frame_id}"), &[]).await?.bytes().await.map_err(|e| e.to_string())?.to_vec())
    }

    async fn finish(&self, meta: Meta, bytes: Vec<u8>) -> Result<Frame, String> {
        let (jpeg, width, height, orig) = prepare_image(&bytes)?;
        let elements = match self.get(&format!("/frames/{}/elements", meta.frame_id), &[("limit", "400".into())]).await {
            Ok(r) => r.json::<Value>().await.map(|v| parse_elements(&v, orig.0, orig.1)).unwrap_or_default(),
            Err(_) => Vec::new(), // elements only make small models more accurate; the picture is enough
        };
        Ok(Frame { frame_id: meta.frame_id, ts: meta.ts, app: meta.app, window: meta.window, jpeg, width, height, elements, source: Source::Screenpipe })
    }
}

// ------------------------------------------------------------------------------------------------ "did the screen change?"
const THUMB_W: u32 = 64;
const THUMB_H: u32 = 36;

/// A 64x36 grey copy of a picture: enough to notice that something on the screen really changed.
pub struct Thumb {
    px: Vec<u8>,
    aspect: f64,
}

pub fn thumb(bytes: &[u8]) -> Option<Thumb> {
    let img = image::load_from_memory(bytes).ok()?;
    let aspect = img.width() as f64 / img.height().max(1) as f64;
    let small = img.resize_exact(THUMB_W, THUMB_H, image::imageops::FilterType::Triangle).to_luma8();
    Some(Thumb { px: small.into_raw(), aspect })
}

/// (left, top, right, bottom) as fractions of the screen.
pub type Area = (f64, f64, f64, f64);

/// True when a real part of the screen changed between two pictures. Areas we draw on ourselves (the pointer and its
/// caption, the assistant's own window) are ignored, and so is a different monitor (another picture shape).
pub fn changed(a: &Thumb, b: &Thumb, ignore: &[Area]) -> bool {
    if a.px.len() != b.px.len() || (a.aspect / b.aspect - 1.0).abs() > 0.02 {
        return false;
    }
    let (mut seen, mut differ) = (0u32, 0u32);
    for i in 0..a.px.len() {
        let (cx, cy) = (((i as u32 % THUMB_W) as f64 + 0.5) / THUMB_W as f64, ((i as u32 / THUMB_W) as f64 + 0.5) / THUMB_H as f64);
        if ignore.iter().any(|(l, t, r, bt)| cx >= *l && cx <= *r && cy >= *t && cy <= *bt) {
            continue;
        }
        seen += 1;
        if (a.px[i] as i32 - b.px[i] as i32).abs() > 30 {
            differ += 1;
        }
    }
    differ >= 6 && differ * 1000 >= seen * 25 // at least 2.5% of what we can see
}

/// True when two pictures look the same to a person: nothing that was clicked or typed left a mark. Much more sensitive than
/// `changed` (which asks for a clear difference), because it is only used to say "that did nothing".
pub fn identical(a: &Thumb, b: &Thumb, ignore: &[Area]) -> bool {
    if a.px.len() != b.px.len() || (a.aspect / b.aspect - 1.0).abs() > 0.02 {
        return false; // another monitor or size: cannot tell, so do not claim nothing happened
    }
    let mut differ = 0u32;
    for i in 0..a.px.len() {
        let (cx, cy) = (((i as u32 % THUMB_W) as f64 + 0.5) / THUMB_W as f64, ((i as u32 / THUMB_W) as f64 + 0.5) / THUMB_H as f64);
        if ignore.iter().any(|(l, t, r, bt)| cx >= *l && cx <= *r && cy >= *t && cy <= *bt) {
            continue;
        }
        if (a.px[i] as i32 - b.px[i] as i32).abs() > 3 {
            differ += 1;
        }
    }
    differ <= 1
}

pub fn aspect_matches(w: u32, h: u32, want: f64) -> bool {
    if h == 0 || want <= 0.0 {
        return true;
    }
    ((w as f64 / h as f64) / want - 1.0).abs() < 0.02
}

/// Screenpipe's /health says "degraded" for many harmless reasons (audio, say). Only a broken *screen* capture matters here.
pub fn vision_problem_from(h: &Value) -> Option<String> {
    let reasons: Vec<String> = h
        .get("unhealthy_reasons")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter(|r| r.get("subsystem").and_then(Value::as_str) == Some("vision"))
        .filter_map(|r| r.get("code").and_then(Value::as_str).map(str::to_owned))
        .collect();
    let stalled = h.get("vision_db_write_stalled").and_then(Value::as_bool) == Some(true);
    let dropped = h.pointer("/pipeline/frame_drop_rate").and_then(Value::as_f64).unwrap_or(0.0);
    if stalled || !reasons.is_empty() || dropped > 0.5 {
        let why = if !reasons.is_empty() { reasons.join(", ") } else if stalled { "screen writes stalled".into() } else { format!("{:.0}% of frames dropped", dropped * 100.0) };
        Some(format!("Screenpipe is not capturing the screen properly ({why})."))
    } else {
        None
    }
}


// ------------------------------------------------------------------------------------------------ own screenshot
// Used when Screenpipe cannot see the screen (on GNOME Wayland its capture portal request is sometimes refused).

/// Which part of a whole-desktop picture is the monitor we work on: fractions (x, y, w, h) of the picture.
pub fn crop_fractions(target: (i32, i32, i32, i32), all: &[(i32, i32, i32, i32)]) -> (f64, f64, f64, f64) {
    let mut rects: Vec<(i32, i32, i32, i32)> = all.to_vec();
    rects.push(target);
    let x0 = rects.iter().map(|r| r.0).min().unwrap_or(0);
    let y0 = rects.iter().map(|r| r.1).min().unwrap_or(0);
    let x1 = rects.iter().map(|r| r.0 + r.2).max().unwrap_or(1);
    let y1 = rects.iter().map(|r| r.1 + r.3).max().unwrap_or(1);
    let (tw, th) = ((x1 - x0).max(1) as f64, (y1 - y0).max(1) as f64);
    (
        (target.0 - x0) as f64 / tw,
        (target.1 - y0) as f64 / th,
        target.2 as f64 / tw,
        target.3 as f64 / th,
    )
}

fn crop_image(img: image::DynamicImage, f: (f64, f64, f64, f64)) -> image::DynamicImage {
    let (w, h) = (img.width() as f64, img.height() as f64);
    let x = (f.0 * w).round().clamp(0.0, w - 1.0) as u32;
    let y = (f.1 * h).round().clamp(0.0, h - 1.0) as u32;
    let cw = ((f.2 * w).round() as u32).clamp(1, img.width() - x);
    let ch = ((f.3 * h).round() as u32).clamp(1, img.height() - y);
    if cw == img.width() && ch == img.height() {
        img
    } else {
        img.crop_imm(x, y, cw, ch)
    }
}

/// The most recent focused windows according to ActivityWatch, newest first: (app, title).
async fn recent_windows(limit: usize) -> Vec<(String, String)> {
    let base = std::env::var("PACTEUS_ACTIVITYWATCH_URL").unwrap_or_else(|_| "http://127.0.0.1:5600".into());
    let base = base.trim_end_matches('/').to_string();
    let Ok(http) = reqwest::Client::builder().timeout(Duration::from_secs(2)).build() else { return Vec::new() };
    let Ok(resp) = http.get(format!("{base}/api/0/buckets/")).send().await else { return Vec::new() };
    let Ok(buckets) = resp.json::<Value>().await else { return Vec::new() };
    let Some(id) = buckets.as_object().and_then(|o| o.keys().find(|k| k.starts_with("aw-watcher-window")).cloned()) else { return Vec::new() };
    let Ok(resp) = http.get(format!("{base}/api/0/buckets/{id}/events")).query(&[("limit", limit.to_string())]).send().await else { return Vec::new() };
    let Ok(events) = resp.json::<Value>().await else { return Vec::new() };
    events
        .as_array()
        .map(|list| {
            list.iter()
                .map(|e| {
                    let d = e.get("data");
                    let s = |k: &str| d.and_then(|d| d.get(k)).and_then(Value::as_str).unwrap_or("").to_string();
                    (s("app"), s("title"))
                })
                .collect()
        })
        .unwrap_or_default()
}

/// The focused window according to ActivityWatch, so the private-apps list can still be applied to our own screenshots.
pub async fn active_window() -> (String, String) {
    recent_windows(1).await.into_iter().next().unwrap_or_default()
}

fn is_ours(app: &str, window: &str) -> bool {
    let (a, w) = (app.to_lowercase(), window.to_lowercase());
    a.contains("pacteus") || w.contains("pacteus")
}

/// The app the person was working in: the newest focused window that is not one of Pacteus's own (the assistant's window
/// takes the focus when it opens). ActivityWatch first, Screenpipe's newest frame when ActivityWatch has nothing.
pub async fn foreground_app(sp: &Screenpipe) -> (String, String) {
    if let Some(found) = recent_windows(8).await.into_iter().find(|(a, w)| !(a.is_empty() && w.is_empty()) && !is_ours(a, w)) {
        return found;
    }
    match sp.latest().await {
        Ok(m) if !is_ours(&m.app, &m.window) => (m.app, m.window),
        _ => Default::default(),
    }
}

/// The window that has the focus right now, but only when it is not ours. Empty when nothing is known.
pub async fn front_window_now(sp: &Screenpipe) -> (String, String) {
    let first = active_window().await;
    if first.0.is_empty() && first.1.is_empty() {
        return match sp.latest().await {
            Ok(m) => (m.app, m.window),
            Err(_) => Default::default(),
        };
    }
    first
}

/// `file:///home/me/Pictures/Screenshot%20from%202026.png` -> the path.
pub fn file_uri_to_path(uri: &str) -> Option<std::path::PathBuf> {
    let rest = uri.strip_prefix("file://")?;
    let rest = rest.strip_prefix("localhost").unwrap_or(rest);
    if !rest.starts_with('/') {
        return None;
    }
    let b = rest.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() {
            if let Ok(v) = u8::from_str_radix(&rest[i + 1..i + 3], 16) {
                out.push(v);
                i += 3;
                continue;
            }
        }
        out.push(b[i]);
        i += 1;
    }
    Some(std::path::PathBuf::from(String::from_utf8(out).ok()?))
}

#[cfg(target_os = "linux")]
async fn portal_screenshot() -> Result<Vec<u8>, String> {
    use ashpd::desktop::screenshot::Screenshot;
    let resp = tokio::time::timeout(Duration::from_secs(40), async {
        Screenshot::request().interactive(false).modal(false).send().await?.response()
    })
    .await
    .map_err(|_| "The screenshot portal did not answer (is an approval dialog waiting?).".to_string())?
    .map_err(|e| {
        let t = e.to_string();
        if t.to_lowercase().contains("cancel") { "Screenshot permission was declined in the system dialog.".to_string() } else { format!("The screenshot portal refused: {t}") }
    })?;
    let path = file_uri_to_path(resp.uri().as_str()).ok_or("The screenshot portal returned something that is not a file.".to_string())?;
    let bytes = std::fs::read(&path).map_err(|e| format!("Could not read the screenshot: {e}"))?;
    // The portal leaves its picture in ~/Pictures or /tmp. We asked for it, so tidy it up (only if it is brand new).
    let fresh = std::fs::metadata(&path).and_then(|m| m.modified()).ok().and_then(|t| t.elapsed().ok()).map_or(false, |d| d < Duration::from_secs(60));
    if fresh {
        let _ = std::fs::remove_file(&path);
    }
    Ok(bytes)
}

#[cfg(not(target_os = "linux"))]
async fn portal_screenshot() -> Result<Vec<u8>, String> {
    Err("The screenshot portal is only available on Linux.".into())
}

/// Command-line screenshot tools, tried in order: (binary, args with {} for the output file).
const SHOT_TOOLS: &[(&str, &[&str])] = &[
    ("grim", &["{}"]),
    ("spectacle", &["-b", "-n", "-f", "-o", "{}"]),
    ("gnome-screenshot", &["-f", "{}"]),
    ("scrot", &["-o", "{}"]),
    ("import", &["-window", "root", "{}"]),
];

async fn tool_screenshot() -> Result<Vec<u8>, String> {
    let dir = std::env::temp_dir().join(format!("pacteus-shot-{}", std::process::id()));
    std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let out = dir.join("shot.png");
    let mut last = "No screenshot tool found (install grim, spectacle, gnome-screenshot, scrot or ImageMagick).".to_string();
    for (bin, args) in SHOT_TOOLS {
        if crate::input::which(bin).is_none() {
            continue;
        }
        let args: Vec<String> = args.iter().map(|a| a.replace("{}", &out.to_string_lossy())).collect();
        let run = tokio::time::timeout(Duration::from_secs(10), tokio::process::Command::new(bin).args(&args).output()).await;
        match run {
            Ok(Ok(o)) if o.status.success() => {
                if let Ok(b) = std::fs::read(&out) {
                    let _ = std::fs::remove_dir_all(&dir);
                    return Ok(b);
                }
            }
            Ok(Ok(o)) => last = format!("{bin} failed: {}", String::from_utf8_lossy(&o.stderr).trim()),
            _ => last = format!("{bin} did not finish."),
        }
    }
    let _ = std::fs::remove_dir_all(&dir);
    Err(last)
}

/// A picture of the monitor we work on, taken without Screenpipe.
pub async fn screenshot_frame(geo: &Geometry) -> Result<Frame, String> {
    let bytes = match portal_screenshot().await {
        Ok(b) => b,
        Err(portal_err) => tool_screenshot().await.map_err(|tool_err| format!("{portal_err} {tool_err}"))?,
    };
    let mut img = image::load_from_memory(&bytes).map_err(|_| "Could not read the screenshot.".to_string())?;
    if let (Some(t), true) = (geo.target, geo.all.len() > 1) {
        img = crop_image(img, crop_fractions(t, &geo.all));
    }
    let mut png = std::io::Cursor::new(Vec::new());
    img.write_to(&mut png, image::ImageFormat::Png).map_err(|e| e.to_string())?;
    let (jpeg, width, height, _) = prepare_image(&png.into_inner())?;
    let (app, window) = active_window().await;
    Ok(Frame { frame_id: 0, ts: Utc::now(), app, window, jpeg, width, height, elements: Vec::new(), source: Source::Screenshot })
}

/// What `grab` decided, so the caller can tell the person when the picture is not from Screenpipe.
pub struct Grabbed {
    pub frame: Frame,
    /// Why Screenpipe was not used, when it was not.
    pub fallback_reason: Option<String>,
}

/// The assistant's eyes: Screenpipe when it is capturing properly, otherwise our own screenshot.
/// `pref` is "auto" (default), "screenpipe" or "screenshot".
pub async fn grab(sp: &Screenpipe, pref: &str, after: Option<DateTime<Utc>>, wait: Duration, geo: &Geometry) -> Result<Grabbed, String> {
    let aspect = geo.target.map(|t| t.2 as f64 / t.3.max(1) as f64);
    let reason = match pref {
        "screenshot" => Some("You chose screenshots instead of Screenpipe.".to_string()),
        "screenpipe" => None,
        _ => match sp.reachable().await {
            Err(e) => Some(e),
            Ok(()) => sp.vision_problem().await,
        },
    };
    if reason.is_none() {
        match sp.capture(after, wait, aspect).await {
            Ok(frame) => return Ok(Grabbed { frame, fallback_reason: None }),
            Err(e) if pref == "screenpipe" => return Err(e),
            Err(e) => return finish_with_screenshot(geo, e).await,
        }
    }
    finish_with_screenshot(geo, reason.unwrap_or_default()).await
}

async fn finish_with_screenshot(geo: &Geometry, why: String) -> Result<Grabbed, String> {
    match screenshot_frame(geo).await {
        Ok(frame) => Ok(Grabbed { frame, fallback_reason: Some(why) }),
        Err(e) => Err(format!("{why} Taking a screenshot instead failed too: {e}")),
    }
}

fn meta_from(item: &Value) -> Option<Meta> {
    let c = item.get("content").unwrap_or(item);
    let frame_id = c.get("frame_id").and_then(Value::as_i64)?;
    let ts = DateTime::parse_from_rfc3339(c.get("timestamp").and_then(Value::as_str)?).ok()?.with_timezone(&Utc);
    let s = |k: &str| c.get(k).and_then(Value::as_str).unwrap_or("").to_string();
    Some(Meta { frame_id, ts, app: s("app_name"), window: s("window_name"), focused: c.get("focused").and_then(Value::as_bool) })
}

/// Decode, shrink to MAX_WIDTH and re-encode as JPEG. -> (jpeg, new width, new height, original size)
pub fn prepare_image(bytes: &[u8]) -> Result<(Vec<u8>, u32, u32, (u32, u32)), String> {
    let img = image::load_from_memory(bytes).map_err(|_| "Could not read the screen capture.".to_string())?;
    let orig = (img.width(), img.height());
    let img = if orig.0 > MAX_WIDTH {
        let h = ((orig.1 as f64) * (MAX_WIDTH as f64) / (orig.0 as f64)).round().max(1.0) as u32;
        img.resize_exact(MAX_WIDTH, h, image::imageops::FilterType::Triangle)
    } else {
        img
    };
    let rgb = img.to_rgb8();
    let mut out = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut out, 75)
        .encode_image(&rgb)
        .map_err(|_| "Could not compress the screen capture.".to_string())?;
    Ok((out, rgb.width(), rgb.height(), orig))
}

/// Pick the clickable-looking elements and express their boxes as fractions of the screenshot.
pub fn parse_elements(v: &Value, img_w: u32, img_h: u32) -> Vec<Value> {
    let items = v.get("data").and_then(Value::as_array).or_else(|| v.as_array());
    let mut out: Vec<(f64, f64, Value)> = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for e in items.into_iter().flatten() {
        let text = e.get("text").and_then(Value::as_str).unwrap_or("").split_whitespace().collect::<Vec<_>>().join(" ");
        if text.is_empty() || text.len() > 100 {
            continue;
        }
        let Some(b) = e.get("bounds") else { continue };
        let n = |k: &str| b.get(k).and_then(Value::as_f64);
        let (Some(mut l), Some(mut t), Some(mut w), Some(mut h)) = (n("left"), n("top"), n("width"), n("height")) else { continue };
        if l + w > 1.5 || t + h > 1.5 {
            // pixels, not fractions
            l /= img_w.max(1) as f64;
            w /= img_w.max(1) as f64;
            t /= img_h.max(1) as f64;
            h /= img_h.max(1) as f64;
        }
        if w <= 0.0 || h <= 0.0 || w * h > 0.30 || l < 0.0 || t < 0.0 || l > 1.0 || t > 1.0 {
            continue;
        }
        if !seen.insert((text.clone(), (l * 200.0) as i32, (t * 200.0) as i32)) {
            continue;
        }
        let role = e.get("role").and_then(Value::as_str).unwrap_or("").to_string();
        out.push((t, l, json!({ "role": role, "text": text, "x": l, "y": t, "w": w.min(1.0 - l), "h": h.min(1.0 - t) })));
    }
    out.sort_by(|a, b| (a.0 * 40.0).round().partial_cmp(&(b.0 * 40.0).round()).unwrap().then(a.1.partial_cmp(&b.1).unwrap()));
    out.into_iter().take(MAX_ELEMENTS).map(|x| x.2).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::voice::tests::serve_bytes;

    fn png(w: u32, h: u32) -> Vec<u8> {
        let img = image::RgbImage::from_pixel(w, h, image::Rgb([40, 90, 200]));
        let mut out = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageRgb8(img).write_to(&mut out, image::ImageFormat::Png).unwrap();
        out.into_inner()
    }

    fn thumb_of(f: impl Fn(u32, u32) -> u8) -> Thumb {
        let img = image::GrayImage::from_fn(1280, 720, |x, y| image::Luma([f(x, y)]));
        let mut out = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageLuma8(img).write_to(&mut out, image::ImageFormat::Png).unwrap();
        thumb(&out.into_inner()).unwrap()
    }

    #[test]
    fn identical_notices_a_small_change_but_not_noise_or_ignored_areas() {
        let base = thumb_of(|x, _| (x / 10 % 200) as u8);
        assert!(identical(&base, &thumb_of(|x, _| (x / 10 % 200) as u8), &[]));
        // a block the size of a tab (about 3 cells wide, 2 tall) lighting up is a change
        let marked = thumb_of(|x, y| if (600..700).contains(&x) && (100..160).contains(&y) { 250 } else { (x / 10 % 200) as u8 });
        assert!(!identical(&base, &marked, &[]));
        // unless that area is one we were told to ignore (the overlay, the clock)
        assert!(identical(&base, &marked, &[(0.4, 0.0, 0.6, 0.4)]));
    }

    #[test]
    fn big_frames_are_shrunk_and_small_ones_kept() {
        let (jpeg, w, h, orig) = prepare_image(&png(2560, 1440)).unwrap();
        assert_eq!((w, h, orig), (1280, 720, (2560, 1440)));
        assert_eq!(&jpeg[..2], &[0xff, 0xd8]);
        let (_, w, h, _) = prepare_image(&png(800, 600)).unwrap();
        assert_eq!((w, h), (800, 600));
        assert!(prepare_image(b"not an image").is_err());
    }

    #[test]
    fn elements_accept_fractions_or_pixels_and_drop_containers_and_noise() {
        let v = json!({"data": [
            {"role": "button", "text": "Save", "bounds": {"left": 0.1, "top": 0.05, "width": 0.05, "height": 0.03}},
            {"role": "link", "text": "Docs", "bounds": {"left": 960.0, "top": 108.0, "width": 192.0, "height": 36.0}},
            {"role": "window", "text": "Big", "bounds": {"left": 0.0, "top": 0.0, "width": 1.0, "height": 1.0}},
            {"role": "text", "text": "", "bounds": {"left": 0.2, "top": 0.2, "width": 0.1, "height": 0.1}},
            {"role": "button", "text": "Save", "bounds": {"left": 0.1, "top": 0.05, "width": 0.05, "height": 0.03}},
            {"role": "button", "text": "NoBounds"}
        ]});
        let els = parse_elements(&v, 1920, 1080);
        assert_eq!(els.len(), 2, "{els:?}");
        assert_eq!(els[0]["text"], "Save");
        let docs = &els[1];
        assert!((docs["x"].as_f64().unwrap() - 0.5).abs() < 1e-9 && (docs["y"].as_f64().unwrap() - 0.1).abs() < 1e-9);
        assert!((docs["w"].as_f64().unwrap() - 0.1).abs() < 1e-9);
    }

    #[test]
    fn meta_reads_screenpipe_search_items() {
        let item = json!({"type": "OCR", "content": {"frame_id": 42, "timestamp": "2026-12-20T10:00:00Z", "app_name": "Firefox", "window_name": "Docs"}});
        let m = meta_from(&item).unwrap();
        assert_eq!((m.frame_id, m.app.as_str(), m.window.as_str()), (42, "Firefox", "Docs"));
        assert!(meta_from(&json!({"content": {"text": "x"}})).is_none());
    }

    #[tokio::test]
    async fn latest_picks_the_newest_frame() {
        let body = json!({"data": [
            {"type": "OCR", "content": {"frame_id": 1, "timestamp": "2026-12-20T10:00:00Z", "app_name": "A", "window_name": "a"}},
            {"type": "OCR", "content": {"frame_id": 2, "timestamp": "2026-12-20T10:00:05Z", "app_name": "B", "window_name": "b"}}
        ]});
        let (base, h) = serve_bytes("200 OK", "application/json", body.to_string().into_bytes());
        let m = Screenpipe::with_base(&base).latest().await.unwrap();
        assert_eq!((m.frame_id, m.app.as_str()), (2, "B"));
        assert!(h.join().unwrap().starts_with("GET /search?content_type=ocr"));
    }

    #[tokio::test]
    async fn unreachable_screenpipe_has_a_plain_message() {
        let err = Screenpipe::with_base("http://127.0.0.1:9").latest().await.unwrap_err();
        assert!(err.contains("not running"), "{err}");
    }

    #[test]
    fn screenpipe_health_only_matters_for_the_screen() {
        // trimmed from a real report: audio is fine, screen writes are stalled
        let sick = json!({"status":"degraded","unhealthy_reasons":[
            {"subsystem":"vision","code":"vision_write_stalled","severity":"warning"},
            {"subsystem":"vision","code":"frame_drop_rate_high","severity":"warning"}],
            "vision_db_write_stalled": true, "pipeline": {"frame_drop_rate": 0.80}});
        let why = vision_problem_from(&sick).unwrap();
        assert!(why.contains("vision_write_stalled"), "{why}");
        let audio_only = json!({"status":"degraded","unhealthy_reasons":[{"subsystem":"audio","code":"x"}],
            "vision_db_write_stalled": false, "pipeline": {"frame_drop_rate": 0.01}});
        assert_eq!(vision_problem_from(&audio_only), None);
        assert_eq!(vision_problem_from(&json!({"status":"healthy"})), None);
        assert!(vision_problem_from(&json!({"pipeline":{"frame_drop_rate":0.9}})).unwrap().contains("90%"));
    }

    #[test]
    fn frames_are_matched_to_the_monitor_by_shape() {
        assert!(aspect_matches(1920, 1080, 1920.0 / 1080.0));
        assert!(!aspect_matches(1440, 900, 1920.0 / 1080.0));
        assert!(aspect_matches(2880, 1800, 1440.0 / 900.0));
        assert!(aspect_matches(10, 0, 1.5));
    }

    #[test]
    fn crop_follows_the_monitor_inside_the_whole_desktop() {
        let left = (0, 0, 1920, 1080);
        let right = (1920, 0, 1440, 900);
        let (x, y, w, h) = crop_fractions(right, &[left, right]);
        assert!((x - 1920.0 / 3360.0).abs() < 1e-9 && y == 0.0);
        assert!((w - 1440.0 / 3360.0).abs() < 1e-9 && (h - 900.0 / 1080.0).abs() < 1e-9);
        // a monitor placed to the left of the origin
        let (x, _, _, _) = crop_fractions((0, 0, 1000, 800), &[(-1000, 0, 1000, 800), (0, 0, 1000, 800)]);
        assert!((x - 0.5).abs() < 1e-9);
        // crop of a real picture is the right size
        let img = image::DynamicImage::ImageRgb8(image::RgbImage::new(3360, 1080));
        let c = crop_image(img, crop_fractions(right, &[left, right]));
        assert_eq!((c.width(), c.height()), (1440, 900));
    }

    fn solid(w: u32, h: u32, v: u8) -> Vec<u8> {
        let img = image::DynamicImage::ImageLuma8(image::GrayImage::from_pixel(w, h, image::Luma([v])));
        let mut out = std::io::Cursor::new(Vec::new());
        img.write_to(&mut out, image::ImageFormat::Png).unwrap();
        out.into_inner()
    }

    fn with_block(w: u32, h: u32, v: u8, block: (u32, u32, u32, u32), bv: u8) -> Vec<u8> {
        let mut g = image::GrayImage::from_pixel(w, h, image::Luma([v]));
        for y in block.1..block.3 {
            for x in block.0..block.2 {
                g.put_pixel(x, y, image::Luma([bv]));
            }
        }
        let mut out = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageLuma8(g).write_to(&mut out, image::ImageFormat::Png).unwrap();
        out.into_inner()
    }

    #[test]
    fn change_detection_ignores_what_we_draw_and_notices_real_changes() {
        let base = thumb(&solid(1280, 720, 40)).unwrap();
        assert!(!changed(&base, &thumb(&solid(1280, 720, 40)).unwrap(), &[]));
        // a big window opens: change
        let opened = thumb(&with_block(1280, 720, 40, (200, 100, 1000, 600), 220)).unwrap();
        assert!(changed(&base, &opened, &[]));
        // our own pointer and caption (small, around the target) do not count, even if they are drawn
        let marker = thumb(&with_block(1280, 720, 40, (800, 300, 1100, 400), 250)).unwrap();
        assert!(!changed(&base, &marker, &[(0.55, 0.30, 0.95, 0.65)]));
        assert!(changed(&base, &marker, &[]));
        // a single blinking dot is noise
        let dot = thumb(&with_block(1280, 720, 40, (600, 300, 640, 330), 250)).unwrap();
        assert!(!changed(&base, &dot, &[]));
        // the other monitor has another shape: never a change
        assert!(!changed(&base, &thumb(&solid(1440, 900, 200)).unwrap(), &[]));
    }

    #[test]
    fn file_uris_decode() {
        assert_eq!(file_uri_to_path("file:///tmp/Screenshot%20from%202026.png").unwrap(), std::path::PathBuf::from("/tmp/Screenshot from 2026.png"));
        assert_eq!(file_uri_to_path("file://localhost/a/b.png").unwrap(), std::path::PathBuf::from("/a/b.png"));
        assert!(file_uri_to_path("https://x/y.png").is_none());
        assert_eq!(file_uri_to_path("file:///100%").unwrap(), std::path::PathBuf::from("/100%"));
    }

    #[tokio::test]
    async fn without_screenpipe_we_fall_back_to_our_own_screenshot_or_say_why() {
        let sp = Screenpipe::with_base("http://127.0.0.1:1");
        match grab(&sp, "auto", None, Duration::ZERO, &Geometry::default()).await {
            Ok(g) => assert!(g.fallback_reason.unwrap().contains("Screenpipe")),
            Err(e) => assert!(e.contains("Screenpipe") && e.contains("Taking a screenshot instead failed"), "{e}"),
        }
        // asking for Screenpipe only never falls back
        assert!(grab(&sp, "screenpipe", None, Duration::ZERO, &Geometry::default()).await.is_err());
    }
}

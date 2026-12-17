use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;
use tauri::image::Image;
use tauri::AppHandle;

pub const TRAY_ID: &str = "pacteus-tray";

#[derive(Clone)]
struct TrayFrames {
    frames: Vec<Image<'static>>,
    interval_ms: u64,
    tooltip: &'static str,
}

struct AnimatorInner {
    state: String,
    frame_idx: usize,
    started: bool,
}

pub struct TrayAnimator {
    inner: Arc<(Mutex<AnimatorInner>, Condvar)>,
    running: Arc<AtomicBool>,
    fallback: Image<'static>,
    idle: TrayFrames,
    sleeping: TrayFrames,
    waking: TrayFrames,
    listening: TrayFrames,
    thinking: TrayFrames,
    curious: TrayFrames,
    patient: TrayFrames,
    concerned: TrayFrames,
    impatient: TrayFrames,
    happy: TrayFrames,
    angry: TrayFrames,
    celebrating: TrayFrames,
    working: TrayFrames,
}

fn decode_png(bytes: &'static [u8], fallback: &Image<'static>) -> Image<'static> {
    Image::from_bytes(bytes).unwrap_or_else(|_| fallback.clone())
}

pub fn normalize_mascot_state(raw: &str) -> &'static str {
    match raw.trim().to_ascii_lowercase().as_str() {
        "sleeping" => "sleeping",
        "waking" => "waking",
        "listening" => "listening",
        "thinking" => "thinking",
        "curious" => "curious",
        "patient" => "patient",
        "concerned" => "concerned",
        "impatient" => "impatient",
        "happy" => "happy",
        "angry" => "angry",
        "celebrating" => "celebrating",
        "working" => "working",
        _ => "idle",
    }
}

impl TrayAnimator {
    pub fn new() -> Self {
        let fallback = Image::from_bytes(include_bytes!("../icons/tray-icon.png"))
            .expect("embedded tray-icon.png must decode cleanly");

        let mk = |raw: &[&'static [u8]], interval_ms: u64, tooltip: &'static str| TrayFrames {
            frames: raw.iter().map(|b| decode_png(b, &fallback)).collect(),
            interval_ms,
            tooltip,
        };

        Self {
            inner: Arc::new((
                Mutex::new(AnimatorInner {
                    state: "idle".to_string(),
                    frame_idx: 0,
                    started: false,
                }),
                Condvar::new(),
            )),
            running: Arc::new(AtomicBool::new(false)),
            idle: mk(&[include_bytes!("../icons/tray/idle.png")], 0, "Pacteus · Idle"),
            sleeping: mk(
                &[
                    include_bytes!("../icons/tray/sleeping_1.png"),
                    include_bytes!("../icons/tray/sleeping_2.png"),
                ],
                2400,
                "Pacteus · Resting",
            ),
            waking: mk(&[include_bytes!("../icons/tray/waking.png")], 0, "Pacteus · Waking"),
            listening: mk(
                &[include_bytes!("../icons/tray/listening.png")],
                0,
                "Pacteus · Listening",
            ),
            thinking: mk(
                &[
                    include_bytes!("../icons/tray/thinking_1.png"),
                    include_bytes!("../icons/tray/thinking_2.png"),
                    include_bytes!("../icons/tray/thinking_3.png"),
                ],
                800,
                "Pacteus · Thinking…",
            ),
            curious: mk(&[include_bytes!("../icons/tray/curious.png")], 0, "Pacteus · Curious"),
            patient: mk(&[include_bytes!("../icons/tray/patient.png")], 0, "Pacteus · Waiting"),
            concerned: mk(
                &[
                    include_bytes!("../icons/tray/concerned_1.png"),
                    include_bytes!("../icons/tray/concerned_2.png"),
                ],
                950,
                "Pacteus · Check-in",
            ),
            impatient: mk(
                &[
                    include_bytes!("../icons/tray/impatient_1.png"),
                    include_bytes!("../icons/tray/impatient_2.png"),
                ],
                850,
                "Pacteus · Needs Attention",
            ),
            happy: mk(&[include_bytes!("../icons/tray/happy.png")], 0, "Pacteus · Happy"),
            angry: mk(
                &[
                    include_bytes!("../icons/tray/angry_1.png"),
                    include_bytes!("../icons/tray/angry_2.png"),
                ],
                750,
                "Pacteus · Rule Alert",
            ),
            celebrating: mk(
                &[
                    include_bytes!("../icons/tray/celebrating_1.png"),
                    include_bytes!("../icons/tray/celebrating_2.png"),
                ],
                850,
                "Pacteus · Milestone!",
            ),
            working: mk(
                &[
                    include_bytes!("../icons/tray/working_1.png"),
                    include_bytes!("../icons/tray/working_2.png"),
                ],
                1300,
                "Pacteus · Focus Active",
            ),
            fallback,
        }
    }

    pub fn initial_icon(&self) -> Image<'static> {
        self.idle
            .frames
            .first()
            .cloned()
            .unwrap_or_else(|| self.fallback.clone())
    }

    fn frames_for(&self, state: &str) -> &TrayFrames {
        match state {
            "sleeping" => &self.sleeping,
            "waking" => &self.waking,
            "listening" => &self.listening,
            "thinking" => &self.thinking,
            "curious" => &self.curious,
            "patient" => &self.patient,
            "concerned" => &self.concerned,
            "impatient" => &self.impatient,
            "happy" => &self.happy,
            "angry" => &self.angry,
            "celebrating" => &self.celebrating,
            "working" => &self.working,
            _ => &self.idle,
        }
    }

    fn apply_frame(&self, app: &AppHandle, state: &str, frame_idx: usize, update_tooltip: bool) {
        let spec = self.frames_for(state);
        let len = spec.frames.len().max(1);
        let img = spec.frames[frame_idx % len].clone();
        let tooltip = spec.tooltip;
        let app_ui = app.clone();
        let _ = app.run_on_main_thread(move || {
            if let Some(tray) = app_ui.tray_by_id(TRAY_ID) {
                let _ = tray.set_icon(Some(img));
                if update_tooltip {
                    let _ = tray.set_tooltip(Some(tooltip));
                }
            }
        });
    }

    pub fn set_state(&self, app: &AppHandle, raw_state: &str) {
        let norm = normalize_mascot_state(raw_state);
        {
            let (lock, cvar) = &*self.inner;
            let mut guard = lock.lock().unwrap();
            if guard.state == norm {
                return;
            }
            guard.state = norm.to_string();
            guard.frame_idx = 0;
            cvar.notify_one();
        }
        self.apply_frame(app, norm, 0, true);
    }

    pub fn start(&self, app: AppHandle) {
        {
            let (lock, _) = &*self.inner;
            let mut guard = lock.lock().unwrap();
            if guard.started {
                return;
            }
            guard.started = true;
        }
        self.running.store(true, Ordering::Release);
        let pair = Arc::clone(&self.inner);
        let running = Arc::clone(&self.running);

        // Pre-clone lightweight Image references for background animation without locking AppState
        let snapshots = [
            ("sleeping", self.sleeping.clone()),
            ("waking", self.waking.clone()),
            ("listening", self.listening.clone()),
            ("thinking", self.thinking.clone()),
            ("curious", self.curious.clone()),
            ("patient", self.patient.clone()),
            ("concerned", self.concerned.clone()),
            ("impatient", self.impatient.clone()),
            ("happy", self.happy.clone()),
            ("angry", self.angry.clone()),
            ("celebrating", self.celebrating.clone()),
            ("working", self.working.clone()),
            ("idle", self.idle.clone()),
        ];

        std::thread::Builder::new()
            .name("pacteus-tray-animator".into())
            .spawn(move || {
                let (lock, cvar) = &*pair;
                let mut guard = lock.lock().unwrap();
                while running.load(Ordering::Acquire) {
                    let cur_state = guard.state.clone();
                    let spec = snapshots
                        .iter()
                        .find(|(k, _)| *k == cur_state.as_str())
                        .map(|(_, v)| v)
                        .unwrap_or(&snapshots[snapshots.len() - 1].1);

                    if spec.frames.len() <= 1 || spec.interval_ms == 0 {
                        guard = cvar.wait(guard).unwrap();
                        continue;
                    }

                    let wait_dur = Duration::from_millis(spec.interval_ms);
                    let (next_guard, wait_res) = cvar.wait_timeout(guard, wait_dur).unwrap();
                    guard = next_guard;
                    if !running.load(Ordering::Acquire) {
                        break;
                    }
                    if wait_res.timed_out() && guard.state == cur_state {
                        guard.frame_idx = (guard.frame_idx + 1) % spec.frames.len();
                        let img = spec.frames[guard.frame_idx].clone();
                        drop(guard);
                        let app_ui = app.clone();
                        let _ = app.run_on_main_thread(move || {
                            if let Some(tray) = app_ui.tray_by_id(TRAY_ID) {
                                let _ = tray.set_icon(Some(img));
                            }
                        });
                        guard = lock.lock().unwrap();
                    }
                }
            })
            .ok();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_mascot_states_decode_valid_tray_sprites() {
        let anim = TrayAnimator::new();
        let all_states = [
            "sleeping",
            "waking",
            "idle",
            "listening",
            "thinking",
            "curious",
            "patient",
            "concerned",
            "impatient",
            "happy",
            "angry",
            "celebrating",
            "working",
        ];
        for st in all_states {
            assert_eq!(normalize_mascot_state(st), st);
            let spec = anim.frames_for(st);
            assert!(!spec.frames.is_empty(), "missing frames for {st}");
            for frame in &spec.frames {
                assert!(frame.width() > 0 && frame.height() > 0);
            }
            assert!(spec.tooltip.starts_with("Pacteus"));
        }
        assert_eq!(anim.frames_for("thinking").frames.len(), 3);
        assert!(anim.frames_for("thinking").interval_ms > 0);
        assert_eq!(anim.frames_for("idle").interval_ms, 0);
    }
}

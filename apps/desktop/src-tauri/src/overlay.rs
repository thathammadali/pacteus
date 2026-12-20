//! The virtual cursor: a transparent, click-through window that draws a cursor gliding to a target, a pulsing ring and a
//! short caption, on top of everything.
//!
//! GNOME on Wayland does not let a normal Wayland window stay on top of others, but it does honour that for X11 windows.
//! So the overlay is a tiny separate process (`pacteus --overlay`) that runs through XWayland. It has no web view, it
//! starts only when the screen assistant needs it, and it exits when the session ends (or when the main app does: it quits
//! when its stdin closes). The main app sends it one JSON command per line:
//!   {"cmd":"setup","x":0,"y":0,"w":1920,"h":1080}            which monitor to cover (default: primary)
//!   {"cmd":"point","x":0.4,"y":0.2,"label":"Save","say":"Click Save","step":"Retrying (2/10)"}   (step is a small header note, empty normally)
//!   {"cmd":"say","say":"…"}                                   a caption with no target
//!   {"cmd":"click"}                                           ripple at the target
//!   {"cmd":"hide"} | {"cmd":"quit"}

use serde::Deserialize;
use std::io::Write;
use std::process::{Child, ChildStdin, Command, Stdio};

#[derive(Debug, Deserialize, Clone, PartialEq)]
#[serde(tag = "cmd", rename_all = "lowercase")]
pub enum Cmd {
    Setup { x: i32, y: i32, w: i32, h: i32 },
    Point { x: f64, y: f64, #[serde(default)] label: String, #[serde(default)] say: String, #[serde(default)] step: String },
    Say { say: String, #[serde(default)] step: String },
    Click,
    Hide,
    Quit,
}

// ------------------------------------------------------------------------------------------------ parent side
pub struct Overlay {
    child: Child,
    stdin: ChildStdin,
}

impl Overlay {
    /// Starts the overlay process. Fails when there is no X display to draw on (no XWayland).
    pub fn spawn() -> Result<Overlay, String> {
        if std::env::var_os("DISPLAY").is_none() {
            return Err("No X display is available for the on-screen cursor (XWayland is off).".into());
        }
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        let mut child = Command::new(exe)
            .arg("--overlay")
            .env("GDK_BACKEND", "x11")
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .spawn()
            .map_err(|e| format!("Could not start the on-screen cursor: {e}"))?;
        let stdin = child.stdin.take().ok_or("Could not talk to the on-screen cursor.")?;
        Ok(Overlay { child, stdin })
    }

    pub fn send(&mut self, cmd: &serde_json::Value) -> bool {
        let mut line = cmd.to_string();
        line.push('\n');
        self.stdin.write_all(line.as_bytes()).and_then(|_| self.stdin.flush()).is_ok()
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    pub fn quit(mut self) {
        let _ = self.send(&serde_json::json!({ "cmd": "quit" }));
        let mut child = self.child;
        drop(self.stdin);
        std::thread::spawn(move || {
            std::thread::sleep(std::time::Duration::from_millis(800));
            let _ = child.kill();
            let _ = child.wait();
        });
    }
}

// ------------------------------------------------------------------------------------------------ pure helpers
pub fn ease_out_cubic(t: f64) -> f64 {
    let t = t.clamp(0.0, 1.0);
    1.0 - (1.0 - t).powi(3)
}

/// Travel time grows with distance but stays quick: 250 ms to 750 ms.
pub fn glide_ms(distance_px: f64) -> f64 {
    (250.0 + distance_px * 0.45).clamp(250.0, 750.0)
}

/// Word-wrap to at most `max_chars` per line (the overlay measures real text on top of this for the box size).
pub fn wrap_words(text: &str, max_chars: usize) -> Vec<String> {
    let mut lines: Vec<String> = Vec::new();
    let mut cur = String::new();
    for word in text.split_whitespace() {
        if !cur.is_empty() && cur.chars().count() + 1 + word.chars().count() > max_chars {
            lines.push(std::mem::take(&mut cur));
        }
        if !cur.is_empty() {
            cur.push(' ');
        }
        cur.push_str(word);
    }
    if !cur.is_empty() {
        lines.push(cur);
    }
    lines.truncate(5);
    lines
}

/// Top-left of a w×h box placed beside (tx, ty) so that it stays on a screen of size sw×sh.
pub fn place_box(tx: f64, ty: f64, w: f64, h: f64, sw: f64, sh: f64) -> (f64, f64) {
    let mut x = tx + 26.0;
    let mut y = ty + 30.0;
    if x + w > sw - 8.0 {
        x = tx - 26.0 - w;
    }
    if y + h > sh - 8.0 {
        y = ty - 30.0 - h;
    }
    (x.clamp(8.0, (sw - w - 8.0).max(8.0)), y.clamp(8.0, (sh - h - 8.0).max(8.0)))
}

// ------------------------------------------------------------------------------------------------ child side
#[cfg(target_os = "linux")]
pub fn run_overlay() -> i32 {
    linux::run()
}

#[cfg(not(target_os = "linux"))]
pub fn run_overlay() -> i32 {
    eprintln!("pacteus: the on-screen cursor is only available on Linux.");
    1
}

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use gtk::cairo;
    use gtk::prelude::*;
    use std::cell::RefCell;
    use std::rc::Rc;
    use std::time::{Duration, Instant};

    struct State {
        w: f64,
        h: f64,
        visible: bool,
        cursor: (f64, f64),
        from: (f64, f64),
        to: (f64, f64),
        moved_at: Instant,
        dur_ms: f64,
        has_target: bool,
        say: String,
        label: String,
        step: String,
        ripple: Option<Instant>,
        born: Instant,
        debug_bg: bool,
        /// Top-left of the monitor we draw for, in desktop pixels.
        origin: (i32, i32),
        /// Where the (small) window is right now, relative to that monitor: left, top, width, height.
        rect: (i32, i32, i32, i32),
    }

    impl State {
        fn pos(&self) -> (f64, f64) {
            let t = ease_out_cubic(self.moved_at.elapsed().as_secs_f64() * 1000.0 / self.dur_ms.max(1.0));
            (self.from.0 + (self.to.0 - self.from.0) * t, self.from.1 + (self.to.1 - self.from.1) * t)
        }
        fn moving(&self) -> bool {
            self.has_target && self.moved_at.elapsed().as_secs_f64() * 1000.0 < self.dur_ms
        }
    }

    pub fn run() -> i32 {
        if gtk::init().is_err() {
            eprintln!("pacteus overlay: could not open the display");
            return 1;
        }
        let display = match gdk::Display::default() {
            Some(d) => d,
            None => return 1,
        };
        let geo = display
            .primary_monitor()
            .or_else(|| display.monitor(0))
            .map(|m| m.geometry())
            .unwrap_or_else(|| gdk::Rectangle::new(0, 0, 1280, 720));
        let state = Rc::new(RefCell::new(State {
            w: geo.width() as f64,
            h: geo.height() as f64,
            visible: false,
            cursor: (geo.width() as f64 / 2.0, geo.height() as f64 * 0.8),
            from: (0.0, 0.0),
            to: (0.0, 0.0),
            moved_at: Instant::now(),
            dur_ms: 1.0,
            has_target: false,
            say: String::new(),
            label: String::new(),
            step: String::new(),
            ripple: None,
            born: Instant::now(),
            debug_bg: std::env::var_os("PACTEUS_OVERLAY_DEBUG_BG").is_some(),
            origin: (geo.x(), geo.y()),
            rect: (0, 0, 2, 2),
        }));

        let win = gtk::Window::new(gtk::WindowType::Toplevel);
        win.set_title("Pacteus screen assistant");
        win.set_app_paintable(true);
        win.set_decorated(false);
        win.set_skip_taskbar_hint(true);
        win.set_skip_pager_hint(true);
        win.set_keep_above(true);
        win.set_accept_focus(false);
        win.set_focus_on_map(false);
        win.set_resizable(true);
        win.set_type_hint(match std::env::var("PACTEUS_OVERLAY_HINT").as_deref() {
            Ok("notification") => gdk::WindowTypeHint::Notification,
            Ok("utility") => gdk::WindowTypeHint::Utility,
            Ok("normal") => gdk::WindowTypeHint::Normal,
            _ => gdk::WindowTypeHint::Dock,
        });
        if let Some(screen) = WidgetExt::screen(&win) {
            if let Some(visual) = screen.rgba_visual() {
                win.set_visual(Some(&visual));
            }
        }
        // The window is only as big as what it shows (the pointer and its caption), not the whole screen: whatever happens
        // to clicks, the rest of the desktop is never covered.
        win.set_default_size(2, 2);
        win.move_(geo.x(), geo.y());

        let area = gtk::DrawingArea::new();
        area.set_size_request(1, 1);
        win.add(&area);
        {
            let st = Rc::clone(&state);
            area.connect_draw(move |_, cr| {
                draw(cr, &st.borrow());
                glib::Propagation::Proceed
            });
        }
        win.connect_realize(|w| click_through(w));
        win.connect_map(|w| click_through(w));
        win.show_all();
        click_through(&win);
        let scratch = cairo::Context::new(&cairo::ImageSurface::create(cairo::Format::ARgb32, 1, 1).expect("scratch surface")).expect("scratch context");

        // Commands from the main app.
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<Cmd>();
        std::thread::spawn(move || {
            use std::io::BufRead;
            for line in std::io::stdin().lock().lines() {
                let Ok(line) = line else { break };
                if let Ok(cmd) = serde_json::from_str::<Cmd>(&line) {
                    if tx.send(cmd).is_err() {
                        return;
                    }
                }
            }
            let _ = tx.send(Cmd::Quit); // the main app is gone
        });
        {
            let st = Rc::clone(&state);
            let win = win.clone();
            let area = area.clone();
            let scratch2 = scratch.clone();
            glib::MainContext::default().spawn_local(async move {
                while let Some(cmd) = rx.recv().await {
                    let mut s = st.borrow_mut();
                    match cmd {
                        Cmd::Quit => {
                            gtk::main_quit();
                            return;
                        }
                        Cmd::Setup { x, y, w, h } => {
                            s.w = w.max(1) as f64;
                            s.h = h.max(1) as f64;
                            s.origin = (x, y);
                            s.rect = (-1, -1, -1, -1); // forces the window to be placed again
                        }
                        Cmd::Point { x, y, label, say, step } => {
                            let target = (x.clamp(0.0, 1.0) * s.w, y.clamp(0.0, 1.0) * s.h);
                            let here = s.pos();
                            s.cursor = here;
                            s.from = here;
                            s.to = target;
                            s.dur_ms = glide_ms(((target.0 - here.0).powi(2) + (target.1 - here.1).powi(2)).sqrt());
                            s.moved_at = Instant::now();
                            s.has_target = true;
                            s.visible = true;
                            (s.label, s.say, s.step) = (label, say, step);
                        }
                        Cmd::Say { say, step } => {
                            s.visible = true;
                            s.has_target = false;
                            (s.label, s.say, s.step) = (String::new(), say, step);
                        }
                        Cmd::Click => s.ripple = Some(Instant::now()),
                        Cmd::Hide => s.visible = false,
                    }
                    fit_window(&win, &scratch2, &mut s);
                    drop(s);
                    area.queue_draw();
                }
            });
        }

        // One ticker. It draws while something moves or pulses and otherwise does nothing.
        {
            let st = Rc::clone(&state);
            let area = area.clone();
            let win = win.clone();
            let scratch3 = scratch.clone();
            glib::timeout_add_local(Duration::from_millis(33), move || {
                let mut s = st.borrow_mut();
                if s.visible {
                    fit_window(&win, &scratch3, &mut s); // shrinks to the target once the glide is over
                    area.queue_draw(); // the window is small, so the pulsing ring is cheap to redraw
                }
                glib::ControlFlow::Continue
            });
        }
        gtk::main();
        0
    }

    fn rounded_rect(cr: &cairo::Context, x: f64, y: f64, w: f64, h: f64, r: f64) {
        cr.new_sub_path();
        cr.arc(x + w - r, y + r, r, -std::f64::consts::FRAC_PI_2, 0.0);
        cr.arc(x + w - r, y + h - r, r, 0.0, std::f64::consts::FRAC_PI_2);
        cr.arc(x + r, y + h - r, r, std::f64::consts::FRAC_PI_2, std::f64::consts::PI);
        cr.arc(x + r, y + r, r, std::f64::consts::PI, 3.0 * std::f64::consts::FRAC_PI_2);
        cr.close_path();
    }

    const ACCENT: (f64, f64, f64) = (0.49, 0.36, 1.0);

    fn draw(cr: &cairo::Context, s: &State) {
        cr.set_operator(cairo::Operator::Source);
        if s.debug_bg {
            cr.set_source_rgba(0.93, 0.94, 0.96, 1.0);
        } else {
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.0);
        }
        let _ = cr.paint();
        cr.set_operator(cairo::Operator::Over);
        if !s.visible {
            return;
        }
        cr.translate(-(s.rect.0 as f64), -(s.rect.1 as f64)); // everything below is in monitor coordinates
        let (px, py) = s.pos();
        if s.has_target {
            // pulsing ring on the target
            let phase = (s.born.elapsed().as_secs_f64() * 1.6).fract();
            let r = 16.0 + phase * 22.0;
            cr.set_line_width(3.0);
            cr.set_source_rgba(ACCENT.0, ACCENT.1, ACCENT.2, 0.85 * (1.0 - phase));
            cr.arc(s.to.0, s.to.1, r, 0.0, std::f64::consts::TAU);
            let _ = cr.stroke();
            cr.set_source_rgba(ACCENT.0, ACCENT.1, ACCENT.2, 0.9);
            cr.set_line_width(2.5);
            cr.arc(s.to.0, s.to.1, 13.0, 0.0, std::f64::consts::TAU);
            let _ = cr.stroke();
            if let Some(t0) = s.ripple {
                let k = t0.elapsed().as_secs_f64() / 0.5;
                if k < 1.0 {
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.9 * (1.0 - k));
                    cr.set_line_width(4.0);
                    cr.arc(s.to.0, s.to.1, 10.0 + k * 40.0, 0.0, std::f64::consts::TAU);
                    let _ = cr.stroke();
                }
            }
            draw_arrow(cr, px, py);
        }
        let text = if s.say.is_empty() { s.label.clone() } else { s.say.clone() };
        if !text.is_empty() {
            draw_bubble(cr, s, &text, if s.has_target { Some(s.to) } else { None });
        }
    }

    fn draw_arrow(cr: &cairo::Context, x: f64, y: f64) {
        let pts = [(0.0, 0.0), (0.0, 17.0), (4.5, 13.0), (8.0, 20.5), (11.0, 19.0), (7.6, 12.0), (13.0, 12.0)];
        let k = 1.5;
        let path = |cr: &cairo::Context, dx: f64, dy: f64| {
            cr.new_path();
            for (i, (a, b)) in pts.iter().enumerate() {
                let (px, py) = (x + dx + a * k, y + dy + b * k);
                if i == 0 { cr.move_to(px, py) } else { cr.line_to(px, py) }
            }
            cr.close_path();
        };
        path(cr, 2.0, 3.0);
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.28);
        let _ = cr.fill();
        path(cr, 0.0, 0.0);
        cr.set_source_rgba(ACCENT.0, ACCENT.1, ACCENT.2, 1.0);
        let _ = cr.fill_preserve();
        cr.set_source_rgba(1.0, 1.0, 1.0, 1.0);
        cr.set_line_width(2.0);
        cr.set_line_join(cairo::LineJoin::Round);
        let _ = cr.stroke();
    }

    /// The caption's lines and its box (x, y, w, h) in monitor coordinates.
    fn bubble_box(cr: &cairo::Context, s: &State, text: &str, target: Option<(f64, f64)>) -> (Vec<String>, f64, f64, f64, f64) {
        cr.select_font_face("Sans", cairo::FontSlant::Normal, cairo::FontWeight::Normal);
        cr.set_font_size(15.0);
        let lines = wrap_words(text, 38);
        let widest = lines.iter().filter_map(|l| cr.text_extents(l).ok()).map(|e| e.width()).fold(120.0_f64, f64::max);
        let (pad, line_h, head_h) = (12.0, 21.0, 18.0);
        let w = widest + pad * 2.0 + 6.0;
        let h = head_h + lines.len() as f64 * line_h + pad;
        let (x, y) = match target {
            Some((tx, ty)) => place_box(tx, ty, w, h, s.w, s.h),
            None => ((s.w - w) / 2.0, 28.0),
        };
        (lines, x, y, w, h)
    }

    /// The smallest window that holds the pointer (also on its way there) and its caption.
    fn wanted_rect(cr: &cairo::Context, s: &State) -> (i32, i32, i32, i32) {
        if !s.visible {
            return (0, 0, 2, 2);
        }
        let mut r: Option<(f64, f64, f64, f64)> = None;
        let mut add = |l: f64, t: f64, rr: f64, b: f64| {
            r = Some(match r {
                Some((a, c, d, e)) => (a.min(l), c.min(t), d.max(rr), e.max(b)),
                None => (l, t, rr, b),
            });
        };
        if s.has_target {
            add(s.to.0 - 50.0, s.to.1 - 50.0, s.to.0 + 50.0, s.to.1 + 60.0); // ring, ripple, arrow
            if s.moving() {
                add(s.from.0 - 50.0, s.from.1 - 50.0, s.from.0 + 50.0, s.from.1 + 60.0);
            }
        }
        let text = if s.say.is_empty() { &s.label } else { &s.say };
        if !text.is_empty() {
            let (_, x, y, w, h) = bubble_box(cr, s, text, if s.has_target { Some(s.to) } else { None });
            add(x - 6.0, y - 6.0, x + w + 6.0, y + h + 6.0);
        }
        let Some((l, t, rr, b)) = r else { return (0, 0, 2, 2) };
        let (l, t) = (l.max(0.0).floor(), t.max(0.0).floor());
        let (rr, b) = (rr.min(s.w).ceil(), b.min(s.h).ceil());
        (l as i32, t as i32, ((rr - l) as i32).max(2), ((b - t) as i32).max(2))
    }

    /// Makes every click and touch fall through to the windows below. Re-applied whenever the window is (re)mapped or moved,
    /// because a compositor may forget it. One pixel is left "solid" in the corner: an *empty* region is read by some
    /// servers as "no shape set", which would make the whole window catch clicks.
    fn click_through(win: &gtk::Window) {
        let region = cairo::Region::create_rectangle(&cairo::RectangleInt::new(0, 0, 1, 1));
        WidgetExt::input_shape_combine_region(win, Some(&region));
        if let Some(gw) = win.window() {
            gw.input_shape_combine_region(&region, 0, 0);
            gw.set_pass_through(true);
        }
    }

    fn fit_window(win: &gtk::Window, scratch: &cairo::Context, s: &mut State) {
        let want = wanted_rect(scratch, s);
        if want != s.rect {
            s.rect = want;
            win.resize(want.2, want.3);
            win.move_(s.origin.0 + want.0, s.origin.1 + want.1);
            click_through(win);
        }
    }

    fn draw_bubble(cr: &cairo::Context, s: &State, text: &str, target: Option<(f64, f64)>) {
        let (lines, x, y, w, h) = bubble_box(cr, s, text, target);
        let (pad, line_h, head_h) = (12.0, 21.0, 18.0);
        rounded_rect(cr, x, y, w, h, 12.0);
        cr.set_source_rgba(0.08, 0.09, 0.12, 0.94);
        let _ = cr.fill_preserve();
        cr.set_source_rgba(ACCENT.0, ACCENT.1, ACCENT.2, 0.9);
        cr.set_line_width(1.5);
        let _ = cr.stroke();
        cr.set_font_size(11.0);
        cr.set_source_rgba(0.72, 0.66, 1.0, 1.0);
        cr.move_to(x + pad, y + 15.0);
        let head = if s.step.is_empty() { "Pacteus".to_string() } else { format!("Pacteus · {}", s.step) };
        let _ = cr.show_text(&head);
        cr.set_font_size(15.0);
        cr.set_source_rgba(0.96, 0.96, 0.98, 1.0);
        for (i, l) in lines.iter().enumerate() {
            cr.move_to(x + pad, y + head_h + 16.0 + i as f64 * line_h);
            let _ = cr.show_text(l);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn commands_parse() {
        let c: Cmd = serde_json::from_str(r#"{"cmd":"point","x":0.5,"y":0.25,"label":"Save","say":"Click Save"}"#).unwrap();
        assert_eq!(c, Cmd::Point { x: 0.5, y: 0.25, label: "Save".into(), say: "Click Save".into(), step: String::new() });
        assert_eq!(serde_json::from_str::<Cmd>(r#"{"cmd":"hide"}"#).unwrap(), Cmd::Hide);
        assert!(serde_json::from_str::<Cmd>(r#"{"cmd":"explode"}"#).is_err());
        assert_eq!(
            serde_json::from_str::<Cmd>(r#"{"cmd":"setup","x":1920,"y":0,"w":1280,"h":720}"#).unwrap(),
            Cmd::Setup { x: 1920, y: 0, w: 1280, h: 720 }
        );
    }

    #[test]
    fn easing_and_glide_time() {
        assert_eq!(ease_out_cubic(0.0), 0.0);
        assert_eq!(ease_out_cubic(1.0), 1.0);
        assert!(ease_out_cubic(0.5) > 0.5);
        assert_eq!(glide_ms(0.0), 250.0);
        assert_eq!(glide_ms(5000.0), 750.0);
    }

    #[test]
    fn captions_wrap_and_stay_on_screen() {
        let lines = wrap_words("Click the File menu in the top left corner of the window to open it", 20);
        assert!(lines.len() >= 3 && lines.iter().all(|l| l.chars().count() <= 20), "{lines:?}");
        let (x, y) = place_box(1900.0, 1060.0, 300.0, 80.0, 1920.0, 1080.0);
        assert!(x + 300.0 <= 1912.0 && y + 80.0 <= 1072.0 && x >= 8.0 && y >= 8.0, "{x},{y}");
        let (x, y) = place_box(100.0, 100.0, 300.0, 80.0, 1920.0, 1080.0);
        assert!(x > 100.0 && y > 100.0);
    }
}

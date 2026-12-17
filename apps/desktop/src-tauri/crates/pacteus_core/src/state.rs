use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;

pub const COMPACT_WIDTH: f64 = 340.0;
pub const COMPACT_HEIGHT: f64 = 170.0;
pub const EXPANDED_WIDTH: f64 = 410.0;
pub const EXPANDED_HEIGHT: f64 = 600.0;
pub const DEFAULT_MAX_WIDTH: f64 = 560.0;
pub const DEFAULT_MAX_HEIGHT: f64 = 760.0;

fn default_max_width() -> f64 {
    DEFAULT_MAX_WIDTH
}

fn default_max_height() -> f64 {
    DEFAULT_MAX_HEIGHT
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DisplayRect {
    pub id: String,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CompanionWindowState {
    pub mode: String, // "compact" | "expanded"
    pub x: Option<f64>,
    pub y: Option<f64>,
    pub width: f64,
    pub height: f64,
    #[serde(default = "default_max_width")]
    pub max_width: f64,
    #[serde(default = "default_max_height")]
    pub max_height: f64,
    pub display_id: Option<String>,
    pub always_on_top: bool,
}

impl Default for CompanionWindowState {
    fn default() -> Self {
        Self {
            mode: "expanded".to_string(),
            x: None,
            y: None,
            width: EXPANDED_WIDTH,
            height: EXPANDED_HEIGHT,
            max_width: DEFAULT_MAX_WIDTH,
            max_height: DEFAULT_MAX_HEIGHT,
            display_id: None,
            always_on_top: true,
        }
    }
}

pub fn load_window_state(path: &Path) -> CompanionWindowState {
    fs::read_to_string(path)
        .ok()
        .and_then(|raw| serde_json::from_str::<CompanionWindowState>(&raw).ok())
        .map(|mut s| {
            if s.mode != "compact" {
                s.mode = "expanded".to_string();
            }
            s.max_width = s.max_width.clamp(340.0, 1600.0);
            s.max_height = s.max_height.clamp(380.0, 1400.0);
            s.width = s.width.clamp(320.0, s.max_width);
            s.height = s.height.clamp(360.0, s.max_height);
            s
        })
        .unwrap_or_default()
}

pub fn save_window_state(path: &Path, state: &CompanionWindowState) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let json = serde_json::to_string_pretty(state).unwrap_or_else(|_| "{}".to_string());
    fs::write(path, json)
}

pub fn clamp_state_to_displays(
    state: &CompanionWindowState,
    displays: &[DisplayRect],
) -> CompanionWindowState {
    let mut out = state.clone();
    if displays.is_empty() {
        return out;
    }
    let (Some(x), Some(y)) = (out.x, out.y) else {
        return out;
    };

    let target = out
        .display_id
        .as_ref()
        .and_then(|id| displays.iter().find(|d| &d.id == id))
        .or_else(|| {
            displays
                .iter()
                .find(|d| x >= d.x && x < d.x + d.width && y >= d.y && y < d.y + d.height)
        })
        .unwrap_or(&displays[0]);

    let clamped_x = x.clamp(target.x, (target.x + target.width - 120.0).max(target.x));
    let clamped_y = y.clamp(target.y, (target.y + target.height - 80.0).max(target.y));
    out.x = Some(clamped_x);
    out.y = Some(clamped_y);
    out.display_id = Some(target.id.clone());
    out
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum AppWindowState {
    /// Main window is visible and unminimized. Floating window must be hidden.
    MainActive,
    /// Main window is minimized by the OS or user. Floating window is visible.
    MainMinimized,
    /// Main window was intentionally hidden to the background. Floating window is visible.
    MainHidden,
    /// Floating window was explicitly summoned via shortcut or tray toggle. Main is hidden/minimized.
    FloatingActive,
    /// Floating window was dismissed to the tray while Main is inactive. Both are hidden.
    TrayHidden,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WindowInput {
    OpenMain,
    HideMainToFloating,
    MainCloseRequested,
    MainMinimizedNative,
    MainRestoredNative,
    MainHiddenNative,
    MainShownNative,
    MainFocusedNative,
    MainUnfocusedNative,
    SummonFloating,
    ToggleFloating,
    HideFloatingToTray,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MainAction {
    NoChange,
    ShowAndFocus,
    Hide,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TransitionOrder {
    HideFloatingThenShowMain,
    HideMainThenShowFloating,
    FloatingOnly,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VisibilityPlan {
    pub next_state: AppWindowState,
    pub main_action: MainAction,
    pub floating_visible: bool,
    pub focus_floating: bool,
    pub order: TransitionOrder,
    pub suppress_stale_focus_restore: bool,
}

#[derive(Debug, Clone)]
pub struct WindowStateMachine {
    state: AppWindowState,
}

impl WindowStateMachine {
    pub fn new(open_main_on_start: bool) -> Self {
        Self {
            state: if open_main_on_start {
                AppWindowState::MainActive
            } else {
                AppWindowState::FloatingActive
            },
        }
    }

    pub fn state(&self) -> AppWindowState {
        self.state
    }

    pub fn derived_visibility(&self) -> (bool, bool) {
        match self.state {
            AppWindowState::MainActive => (true, false),
            AppWindowState::MainMinimized
            | AppWindowState::MainHidden
            | AppWindowState::FloatingActive => (false, true),
            AppWindowState::TrayHidden => (false, false),
        }
    }

    pub fn transition(&mut self, input: WindowInput) -> Option<VisibilityPlan> {
        match input {
            // Focus loss, Alt+Tab, and clicking another application must NEVER trigger Floating.
            WindowInput::MainUnfocusedNative => None,

            WindowInput::OpenMain => {
                self.state = AppWindowState::MainActive;
                Some(VisibilityPlan {
                    next_state: AppWindowState::MainActive,
                    main_action: MainAction::ShowAndFocus,
                    floating_visible: false,
                    focus_floating: false,
                    order: TransitionOrder::HideFloatingThenShowMain,
                    suppress_stale_focus_restore: false,
                })
            }

            WindowInput::MainRestoredNative
            | WindowInput::MainShownNative
            | WindowInput::MainFocusedNative => {
                if self.state != AppWindowState::MainActive {
                    self.state = AppWindowState::MainActive;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::MainActive,
                        main_action: MainAction::NoChange,
                        floating_visible: false,
                        focus_floating: false,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: false,
                    })
                } else {
                    None
                }
            }

            WindowInput::MainMinimizedNative => {
                if self.state == AppWindowState::MainActive {
                    self.state = AppWindowState::MainMinimized;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::MainMinimized,
                        main_action: MainAction::NoChange,
                        floating_visible: true,
                        focus_floating: false,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: true,
                    })
                } else {
                    None
                }
            }

            WindowInput::MainHiddenNative => {
                if self.state == AppWindowState::MainActive {
                    self.state = AppWindowState::MainHidden;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::MainHidden,
                        main_action: MainAction::NoChange,
                        floating_visible: true,
                        focus_floating: false,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: true,
                    })
                } else {
                    None
                }
            }

            WindowInput::MainCloseRequested | WindowInput::HideMainToFloating => match self.state {
                AppWindowState::MainActive | AppWindowState::MainMinimized => {
                    self.state = AppWindowState::MainHidden;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::MainHidden,
                        main_action: MainAction::Hide,
                        floating_visible: true,
                        focus_floating: false,
                        order: TransitionOrder::HideMainThenShowFloating,
                        suppress_stale_focus_restore: true,
                    })
                }
                AppWindowState::TrayHidden if input == WindowInput::MainCloseRequested => {
                    Some(VisibilityPlan {
                        next_state: AppWindowState::TrayHidden,
                        main_action: MainAction::Hide,
                        floating_visible: false,
                        focus_floating: false,
                        order: TransitionOrder::HideMainThenShowFloating,
                        suppress_stale_focus_restore: true,
                    })
                }
                _ => None,
            },

            WindowInput::SummonFloating => match self.state {
                AppWindowState::MainActive => {
                    self.state = AppWindowState::FloatingActive;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::FloatingActive,
                        main_action: MainAction::Hide,
                        floating_visible: true,
                        focus_floating: true,
                        order: TransitionOrder::HideMainThenShowFloating,
                        suppress_stale_focus_restore: true,
                    })
                }
                AppWindowState::MainMinimized
                | AppWindowState::MainHidden
                | AppWindowState::TrayHidden
                | AppWindowState::FloatingActive => {
                    self.state = AppWindowState::FloatingActive;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::FloatingActive,
                        main_action: MainAction::NoChange,
                        floating_visible: true,
                        focus_floating: true,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: false,
                    })
                }
            },

            WindowInput::ToggleFloating => match self.state {
                AppWindowState::MainActive => {
                    self.state = AppWindowState::FloatingActive;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::FloatingActive,
                        main_action: MainAction::Hide,
                        floating_visible: true,
                        focus_floating: true,
                        order: TransitionOrder::HideMainThenShowFloating,
                        suppress_stale_focus_restore: true,
                    })
                }
                AppWindowState::FloatingActive
                | AppWindowState::MainMinimized
                | AppWindowState::MainHidden => {
                    self.state = AppWindowState::TrayHidden;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::TrayHidden,
                        main_action: MainAction::NoChange,
                        floating_visible: false,
                        focus_floating: false,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: false,
                    })
                }
                AppWindowState::TrayHidden => {
                    self.state = AppWindowState::FloatingActive;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::FloatingActive,
                        main_action: MainAction::NoChange,
                        floating_visible: true,
                        focus_floating: true,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: false,
                    })
                }
            },

            WindowInput::HideFloatingToTray => match self.state {
                AppWindowState::FloatingActive
                | AppWindowState::MainMinimized
                | AppWindowState::MainHidden => {
                    self.state = AppWindowState::TrayHidden;
                    Some(VisibilityPlan {
                        next_state: AppWindowState::TrayHidden,
                        main_action: MainAction::NoChange,
                        floating_visible: false,
                        focus_floating: false,
                        order: TransitionOrder::FloatingOnly,
                        suppress_stale_focus_restore: false,
                    })
                }
                AppWindowState::MainActive | AppWindowState::TrayHidden => None,
            },
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mutual_exclusion_holds_across_every_state() {
        for state in [
            AppWindowState::MainActive,
            AppWindowState::MainMinimized,
            AppWindowState::MainHidden,
            AppWindowState::FloatingActive,
            AppWindowState::TrayHidden,
        ] {
            let mut sm = WindowStateMachine::new(true);
            sm.state = state;
            let (main_vis, float_vis) = sm.derived_visibility();
            assert!(!(main_vis && float_vis), "Both windows visible in state {state:?}");
        }
    }

    #[test]
    fn focus_loss_never_shows_floating_window() {
        let mut sm = WindowStateMachine::new(true);
        assert_eq!(sm.state(), AppWindowState::MainActive);
        assert_eq!(sm.derived_visibility(), (true, false));

        // Clicking another app on any monitor or pressing Alt+Tab sends MainUnfocusedNative.
        assert_eq!(sm.transition(WindowInput::MainUnfocusedNative), None);
        assert_eq!(sm.state(), AppWindowState::MainActive);
        assert_eq!(sm.derived_visibility(), (true, false));
    }

    #[test]
    fn minimize_and_restore_cycle_is_mutually_exclusive() {
        let mut sm = WindowStateMachine::new(true);

        // Native OS minimize shows Floating without touching focus on floating
        let p1 = sm.transition(WindowInput::MainMinimizedNative).unwrap();
        assert_eq!(p1.next_state, AppWindowState::MainMinimized);
        assert!(p1.floating_visible);
        assert_eq!(sm.derived_visibility(), (false, true));

        // Unfocused while minimized still does nothing
        assert_eq!(sm.transition(WindowInput::MainUnfocusedNative), None);
        assert_eq!(sm.derived_visibility(), (false, true));

        // Native restore hides Floating immediately
        let p2 = sm.transition(WindowInput::MainRestoredNative).unwrap();
        assert_eq!(p2.next_state, AppWindowState::MainActive);
        assert!(!p2.floating_visible);
        assert_eq!(sm.derived_visibility(), (true, false));

        // Minimize again and restore via focus-restore guard (Wayland dock click fallback)
        assert!(sm.transition(WindowInput::MainMinimizedNative).is_some());
        let p3 = sm.transition(WindowInput::MainFocusedNative).unwrap();
        assert_eq!(p3.next_state, AppWindowState::MainActive);
        assert!(!p3.floating_visible);
        assert_eq!(sm.derived_visibility(), (true, false));
    }

    #[test]
    fn open_main_and_hide_main_respect_hide_before_show_ordering() {
        let mut sm = WindowStateMachine::new(false);
        assert_eq!(sm.state(), AppWindowState::FloatingActive);
        assert_eq!(sm.derived_visibility(), (false, true));

        let open_plan = sm.transition(WindowInput::OpenMain).unwrap();
        assert_eq!(open_plan.next_state, AppWindowState::MainActive);
        assert_eq!(open_plan.main_action, MainAction::ShowAndFocus);
        assert!(!open_plan.floating_visible);
        assert_eq!(open_plan.order, TransitionOrder::HideFloatingThenShowMain);

        let close_plan = sm.transition(WindowInput::MainCloseRequested).unwrap();
        assert_eq!(close_plan.next_state, AppWindowState::MainHidden);
        assert_eq!(close_plan.main_action, MainAction::Hide);
        assert!(close_plan.floating_visible);
        assert_eq!(close_plan.order, TransitionOrder::HideMainThenShowFloating);
        assert!(close_plan.suppress_stale_focus_restore);
    }

    #[test]
    fn summon_and_toggle_floating_hide_main_before_showing_floating() {
        let mut sm = WindowStateMachine::new(true);

        let summon = sm.transition(WindowInput::SummonFloating).unwrap();
        assert_eq!(summon.next_state, AppWindowState::FloatingActive);
        assert_eq!(summon.main_action, MainAction::Hide);
        assert!(summon.floating_visible);
        assert!(summon.focus_floating);
        assert_eq!(summon.order, TransitionOrder::HideMainThenShowFloating);

        // Tray toggle from FloatingActive hides Floating to TrayHidden
        let toggle_off = sm.transition(WindowInput::ToggleFloating).unwrap();
        assert_eq!(toggle_off.next_state, AppWindowState::TrayHidden);
        assert!(!toggle_off.floating_visible);
        assert_eq!(sm.derived_visibility(), (false, false));

        // Tray toggle from TrayHidden shows FloatingActive
        let toggle_on = sm.transition(WindowInput::ToggleFloating).unwrap();
        assert_eq!(toggle_on.next_state, AppWindowState::FloatingActive);
        assert!(toggle_on.floating_visible);
    }

    #[test]
    fn tray_hidden_suppresses_spurious_minimize_until_reopened_or_toggled() {
        let mut sm = WindowStateMachine::new(false);
        assert_eq!(
            sm.transition(WindowInput::HideFloatingToTray).unwrap().next_state,
            AppWindowState::TrayHidden
        );
        assert_eq!(sm.transition(WindowInput::MainMinimizedNative), None);
        assert_eq!(sm.derived_visibility(), (false, false));

        // Re-opening Main resets into MainActive; subsequent minimize brings Floating back
        assert!(sm.transition(WindowInput::OpenMain).is_some());
        assert!(sm.transition(WindowInput::MainMinimizedNative).is_some());
        assert_eq!(sm.derived_visibility(), (false, true));
    }

    #[test]
    fn persists_and_clamps_window_bounds_across_displays() {
        let tmp = std::env::temp_dir().join("pacteus_tauri_state_test.json");
        let st = CompanionWindowState {
            mode: "compact".into(),
            x: Some(4500.0),
            y: Some(2200.0),
            width: 900.0,
            height: 950.0,
            max_width: DEFAULT_MAX_WIDTH,
            max_height: DEFAULT_MAX_HEIGHT,
            display_id: Some("HDMI-1".into()),
            always_on_top: true,
        };
        save_window_state(&tmp, &st).unwrap();
        let loaded = load_window_state(&tmp);
        assert_eq!(loaded.mode, "compact");
        assert!(loaded.width <= DEFAULT_MAX_WIDTH);
        assert!(loaded.height <= DEFAULT_MAX_HEIGHT);

        let clamped = clamp_state_to_displays(
            &loaded,
            &[DisplayRect {
                id: "HDMI-1".into(),
                x: 0.0,
                y: 0.0,
                width: 1920.0,
                height: 1080.0,
            }],
        );
        assert!(clamped.x.unwrap() <= 1800.0);
        assert!(clamped.y.unwrap() <= 1000.0);
        let _ = fs::remove_file(tmp);
    }
}

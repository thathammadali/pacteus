use crate::platform;
use crate::AppState;
use pacteus_core::state::{
    AppWindowState, MainAction, TransitionOrder, VisibilityPlan, WindowInput, WindowStateMachine,
};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager};

struct ControllerInner {
    machine: WindowStateMachine,
    suppress_focus_restore_until: Option<Instant>,
}

pub struct WindowController {
    inner: Mutex<ControllerInner>,
    reconciling: Arc<AtomicBool>,
}

struct ReconcileGuard(Arc<AtomicBool>);

impl Drop for ReconcileGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

fn is_native_echo(input: WindowInput) -> bool {
    matches!(
        input,
        WindowInput::MainMinimizedNative
            | WindowInput::MainRestoredNative
            | WindowInput::MainHiddenNative
            | WindowInput::MainShownNative
            | WindowInput::MainFocusedNative
    )
}

impl WindowController {
    pub fn new(open_main_on_start: bool) -> Self {
        Self {
            inner: Mutex::new(ControllerInner {
                machine: WindowStateMachine::new(open_main_on_start),
                suppress_focus_restore_until: None,
            }),
            reconciling: Arc::new(AtomicBool::new(false)),
        }
    }

    pub fn state(&self) -> AppWindowState {
        self.inner.lock().unwrap().machine.state()
    }

    /// Applies the initial visibility plan synchronously during Tauri `setup()`.
    pub fn initialize_windows(&self, app: &AppHandle) {
        let state = self.state();
        let plan = match state {
            AppWindowState::MainActive => VisibilityPlan {
                next_state: AppWindowState::MainActive,
                main_action: MainAction::ShowAndFocus,
                floating_visible: false,
                focus_floating: false,
                order: TransitionOrder::HideFloatingThenShowMain,
                suppress_stale_focus_restore: false,
            },
            _ => VisibilityPlan {
                next_state: AppWindowState::FloatingActive,
                main_action: MainAction::Hide,
                floating_visible: true,
                focus_floating: false,
                order: TransitionOrder::HideMainThenShowFloating,
                suppress_stale_focus_restore: false,
            },
        };
        let _guard = self.begin_reconcile();
        apply_plan(app, plan);
    }

    /// Central entry point for every window lifecycle event and user command.
    pub fn dispatch(&self, app: &AppHandle, input: WindowInput) {
        if self.reconciling.load(Ordering::Acquire) && is_native_echo(input) {
            return;
        }

        let plan = {
            let mut inner = self.inner.lock().unwrap();
            if input == WindowInput::MainFocusedNative
                && inner
                    .suppress_focus_restore_until
                    .is_some_and(|deadline| Instant::now() < deadline)
            {
                return;
            }
            let Some(plan) = inner.machine.transition(input) else {
                return;
            };
            if plan.suppress_stale_focus_restore {
                inner.suppress_focus_restore_until =
                    Some(Instant::now() + Duration::from_millis(250));
            } else if matches!(
                input,
                WindowInput::OpenMain
                    | WindowInput::MainRestoredNative
                    | WindowInput::MainShownNative
                    | WindowInput::MainFocusedNative
            ) {
                inner.suppress_focus_restore_until = None;
            }
            plan
        };

        let app_clone = app.clone();
        let flag = Arc::clone(&self.reconciling);
        let _ = app.run_on_main_thread(move || {
            let _guard = ReconcileGuard(flag);
            _guard.0.store(true, Ordering::Release);
            apply_plan(&app_clone, plan);
        });
    }

    fn begin_reconcile(&self) -> ReconcileGuard {
        let guard = ReconcileGuard(Arc::clone(&self.reconciling));
        self.reconciling.store(true, Ordering::Release);
        guard
    }
}

fn hide_floating(app: &AppHandle) {
    if let Some(comp) = app.get_webview_window("companion") {
        if comp.is_visible().unwrap_or(false) {
            platform::capture_floating_position(app, &comp);
            let _ = comp.hide();
        }
    }
}

fn show_floating(app: &AppHandle, focus: bool) {
    let always_on_top = app
        .try_state::<AppState>()
        .map(|s| s.window_state.lock().unwrap().always_on_top)
        .unwrap_or(true);
    if let Some(comp) = app.get_webview_window("companion") {
        platform::show_floating_window(app, &comp, always_on_top, focus);
    }
}

fn apply_main(app: &AppHandle, action: MainAction) {
    let Some(main) = app.get_webview_window("main") else {
        return;
    };
    match action {
        MainAction::NoChange => {}
        MainAction::Hide => {
            if main.is_visible().unwrap_or(false) {
                let _ = main.hide();
            }
        }
        MainAction::ShowAndFocus => {
            let _ = main.set_always_on_top(false);
            if main.is_minimized().unwrap_or(false) {
                let _ = main.unminimize();
            }
            if !main.is_visible().unwrap_or(false) {
                let _ = main.show();
            }
            let _ = main.set_focus();
        }
    }
}

fn apply_plan(app: &AppHandle, plan: VisibilityPlan) {
    match plan.order {
        TransitionOrder::HideFloatingThenShowMain => {
            if plan.main_action == MainAction::ShowAndFocus {
                if let Some(main) = app.get_webview_window("main") {
                    platform::show_and_focus_main_window(app, &main, !plan.floating_visible);
                } else if !plan.floating_visible {
                    hide_floating(app);
                }
            } else {
                hide_floating(app);
                apply_main(app, plan.main_action);
            }
        }
        TransitionOrder::HideMainThenShowFloating => {
            apply_main(app, plan.main_action);
            if plan.floating_visible {
                show_floating(app, plan.focus_floating);
            } else {
                hide_floating(app);
            }
        }
        TransitionOrder::FloatingOnly => {
            if plan.floating_visible {
                show_floating(app, plan.focus_floating);
            } else {
                hide_floating(app);
            }
        }
    }
}

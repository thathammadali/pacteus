use crate::AppState;
use pacteus_core::state::WindowInput;
use tauri::{AppHandle, Manager, WebviewWindow};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::UI::Shell::{DefSubclassProc, RemoveWindowSubclass, SetWindowSubclass};
use windows::Win32::UI::WindowsAndMessaging::{
    IsIconic, IsWindowVisible, SetWindowPos, ShowWindow, HWND_NOTOPMOST, HWND_TOPMOST,
    SIZE_MAXIMIZED, SIZE_MINIMIZED, SIZE_RESTORED, SWP_ASYNCWINDOWPOS, SWP_NOACTIVATE, SWP_NOMOVE,
    SWP_NOSIZE, SW_SHOWNOACTIVATE, WM_NCDESTROY, WM_SHOWWINDOW, WM_SIZE,
};

const MAIN_SUBCLASS_ID: usize = 0x504F_5301;

pub fn install_main_window_hooks(app: &AppHandle, main_win: &WebviewWindow) {
    let Ok(hwnd) = main_win.hwnd() else {
        return;
    };
    let boxed_app = Box::new(app.clone());
    let ptr = Box::into_raw(boxed_app) as usize;
    unsafe {
        let installed = SetWindowSubclass(
            hwnd,
            Some(main_window_subclass_proc),
            MAIN_SUBCLASS_ID,
            ptr,
        );
        if !installed.as_bool() {
            drop(Box::from_raw(ptr as *mut AppHandle));
        }
    }
}

unsafe extern "system" fn main_window_subclass_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
    uidsubclass: usize,
    dwrefdata: usize,
) -> LRESULT {
    if msg == WM_NCDESTROY {
        let _ = RemoveWindowSubclass(hwnd, Some(main_window_subclass_proc), uidsubclass);
        if dwrefdata != 0 {
            drop(Box::from_raw(dwrefdata as *mut AppHandle));
        }
        return DefSubclassProc(hwnd, msg, wparam, lparam);
    }

    // Run default processing first so IsIconic / IsWindowVisible reflect the updated Win32 state.
    let res = DefSubclassProc(hwnd, msg, wparam, lparam);
    if dwrefdata == 0 {
        return res;
    }

    let app = &*(dwrefdata as *const AppHandle);
    let Some(state) = app.try_state::<AppState>() else {
        return res;
    };

    match msg {
        WM_SIZE => {
            let resize_kind = wparam.0 as u32;
            if resize_kind == SIZE_MINIMIZED {
                state
                    .window_controller
                    .dispatch(app, WindowInput::MainMinimizedNative);
            } else if (resize_kind == SIZE_RESTORED || resize_kind == SIZE_MAXIMIZED)
                && !IsIconic(hwnd).as_bool()
                && IsWindowVisible(hwnd).as_bool()
            {
                state
                    .window_controller
                    .dispatch(app, WindowInput::MainRestoredNative);
            }
        }
        WM_SHOWWINDOW => {
            if wparam.0 == 0 && lparam.0 == 0 {
                state
                    .window_controller
                    .dispatch(app, WindowInput::MainHiddenNative);
            } else if wparam.0 != 0 && !IsIconic(hwnd).as_bool() {
                state
                    .window_controller
                    .dispatch(app, WindowInput::MainShownNative);
            }
        }
        // Explicitly ignore WM_ACTIVATE / WM_ACTIVATEAPP / WM_KILLFOCUS / WM_SETFOCUS:
        // losing focus or switching apps via Alt+Tab must never show the Floating window.
        _ => {}
    }

    res
}

pub fn show_floating_window(
    _app: &AppHandle,
    comp: &WebviewWindow,
    always_on_top: bool,
    focus: bool,
) {
    if !comp.is_visible().unwrap_or(false) {
        if comp.is_minimized().unwrap_or(false) {
            let _ = comp.unminimize();
        }
        if focus {
            let _ = comp.show();
        } else if let Ok(hwnd) = comp.hwnd() {
            unsafe {
                let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
            }
        } else {
            let _ = comp.show();
        }
    }

    apply_floating_always_on_top(_app, comp, always_on_top);
    if focus {
        let _ = comp.set_focus();
    }
}

pub fn apply_floating_always_on_top(
    _app: &AppHandle,
    comp: &WebviewWindow,
    always_on_top: bool,
) {
    let _ = comp.set_always_on_top(always_on_top);
    if let Ok(hwnd) = comp.hwnd() {
        let insert_after = if always_on_top {
            HWND_TOPMOST
        } else {
            HWND_NOTOPMOST
        };
        unsafe {
            let _ = SetWindowPos(
                hwnd,
                Some(insert_after),
                0,
                0,
                0,
                0,
                SWP_ASYNCWINDOWPOS | SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            );
        }
    }
}

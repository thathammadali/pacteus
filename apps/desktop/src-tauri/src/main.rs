#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    #[cfg(target_os = "linux")]
    {
        // Mitigate WebKitGTK 4.1 + NVIDIA + Wayland DMA-BUF freeze/SEGV crashes
        if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
            std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
        }
        // Run native Wayland by default on Wayland sessions.
        // Provide an explicit opt-in escape hatch for X11 testing/environments.
        if std::env::var("PACTEUS_FORCE_X11").as_deref() == Ok("1")
            || std::env::var("PERSONAL_OS_FORCE_X11").as_deref() == Ok("1")
        {
            std::env::set_var("GDK_BACKEND", "x11");
        }
    }

    pacteus_desktop_lib::run();
}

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

    // `pacteus --overlay` is the on-screen cursor process the screen assistant starts itself (it needs X11/XWayland to stay on
    // top of other windows, so it runs apart from the Wayland app).
    if std::env::args().skip(1).any(|a| a == "--overlay") {
        std::process::exit(pacteus_desktop_lib::overlay::run_overlay());
    }

    // `pacteus --voice-toggle` (also --voice-start / --voice-stop / --voice-cancel) tells the running app to start or stop
    // voice input and exits. Bind it to a key in your desktop's keyboard settings where a global hotkey is not possible.
    let cmd = std::env::args().skip(1).find_map(|a| match a.as_str() {
        "--voice-toggle" => Some("toggle"),
        "--voice-start" => Some("start"),
        "--voice-stop" => Some("stop"),
        "--voice-cancel" => Some("cancel"),
        "--assist-toggle" => Some("assist-toggle"),
        "--assist-start" => Some("assist-start"),
        "--assist-stop" => Some("assist-stop"),
        _ => None,
    });
    if let Some(cmd) = cmd {
        match pacteus_desktop_lib::voice::send_trigger(cmd) {
            Ok(()) => std::process::exit(0),
            Err(e) => {
                eprintln!("pacteus: {e}");
                std::process::exit(1);
            }
        }
    }

    pacteus_desktop_lib::run();
}

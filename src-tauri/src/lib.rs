use std::net::TcpListener;
use std::sync::Mutex;

use tauri::{AppHandle, Manager, RunEvent, State};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

/// The TCP port assigned to the Python sidecar at launch. Stored in Tauri's
/// app state so the WebView can fetch it through `get_sidecar_port`.
struct SidecarPort(u16);

/// The handle to the spawned sidecar process. Wrapped in a Mutex/Option so
/// the process can be terminated exactly once on app exit. Without this, the
/// Python child process is orphaned when the Tauri parent dies — leading to
/// leaked sidecars on every dev iteration.
struct SidecarChild(Mutex<Option<CommandChild>>);

#[tauri::command]
fn get_sidecar_port(state: State<'_, SidecarPort>) -> u16 {
    state.0
}

/// Bind to port 0, ask the OS for a free port, then drop the listener so the
/// sidecar can grab it. Documented in docs/decisions/0003-port-handshake.md.
fn reserve_free_port() -> std::io::Result<u16> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let port = listener.local_addr()?.port();
    drop(listener);
    Ok(port)
}

fn spawn_sidecar(
    app: &AppHandle,
    port: u16,
) -> Result<CommandChild, Box<dyn std::error::Error>> {
    let sidecar = app
        .shell()
        .sidecar("textbased-sidecar")?
        .args(["--port", &port.to_string()]);

    let (mut rx, child) = sidecar.spawn()?;

    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(line) => {
                    log::info!("sidecar: {}", String::from_utf8_lossy(&line).trim_end());
                }
                CommandEvent::Stderr(line) => {
                    log::info!("sidecar: {}", String::from_utf8_lossy(&line).trim_end());
                }
                CommandEvent::Error(e) => log::error!("sidecar error: {}", e),
                CommandEvent::Terminated(t) => log::warn!("sidecar terminated: {:?}", t),
                _ => {}
            }
        }
    });

    Ok(child)
}

fn shutdown_sidecar(app: &AppHandle) {
    if let Some(state) = app.try_state::<SidecarChild>() {
        if let Ok(mut guard) = state.0.lock() {
            if let Some(child) = guard.take() {
                log::info!("terminating sidecar (pid {})", child.pid());
                if let Err(e) = child.kill() {
                    log::warn!("failed to kill sidecar: {}", e);
                }
            }
        }
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![get_sidecar_port])
        .setup(|app| {
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            let port = reserve_free_port()?;
            log::info!("reserved sidecar port: {}", port);
            app.manage(SidecarPort(port));

            let child = spawn_sidecar(app.handle(), port)?;
            app.manage(SidecarChild(Mutex::new(Some(child))));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|app_handle, event| match event {
        RunEvent::ExitRequested { .. } | RunEvent::Exit => {
            shutdown_sidecar(app_handle);
        }
        _ => {}
    });
}

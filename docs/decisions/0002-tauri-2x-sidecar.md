# ADR 0002: Tauri 2.x sidecar via `tauri-plugin-shell`

**Status:** Accepted
**Date:** 2026-05-03

## Context

Tauri 1.x exposed sidecar process spawning under `tauri::api::process::Command`. Tauri 2.x removed that surface; sidecars are now part of the official `tauri-plugin-shell` crate. TextBased is locked to Tauri 2.x (PRD §6.1), so 1.x guidance does not apply. We need a single canonical pattern for spawning the Python sidecar so future-us does not re-litigate it.

## Decision

Spawn the Python sidecar from Rust using `tauri-plugin-shell`. The sidecar binary path is declared in `tauri.conf.json` under `bundle.externalBin`, and a free TCP port is reserved by Tauri before spawn (see ADR 0003).

### Cargo dependency

```toml
# src-tauri/Cargo.toml
[dependencies]
tauri = { version = "2", features = [] }
tauri-plugin-shell = "2"
```

### Plugin registration

```rust
// src-tauri/src/lib.rs
fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![get_sidecar_port])
        .setup(|app| {
            spawn_sidecar(app.handle().clone())?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
```

### Spawning the sidecar

```rust
use tauri::Manager;
use tauri_plugin_shell::ShellExt;
use tauri_plugin_shell::process::CommandEvent;

fn spawn_sidecar(app: tauri::AppHandle) -> tauri::Result<()> {
    let port = reserve_free_port()?;          // see ADR 0003
    app.manage(SidecarPort(port));

    let sidecar = app
        .shell()
        .sidecar("textbased-sidecar")?         // resolves to externalBin entry
        .args(["--port", &port.to_string()]);

    let (mut rx, _child) = sidecar.spawn()?;

    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(line) => log::info!("sidecar: {}", String::from_utf8_lossy(&line)),
                CommandEvent::Stderr(line) => log::warn!("sidecar: {}", String::from_utf8_lossy(&line)),
                CommandEvent::Error(e)     => log::error!("sidecar error: {}", e),
                CommandEvent::Terminated(t) => log::error!("sidecar terminated: {:?}", t),
                _ => {}
            }
        }
    });
    Ok(())
}

#[tauri::command]
fn get_sidecar_port(state: tauri::State<'_, SidecarPort>) -> u16 { state.0 }

struct SidecarPort(u16);
```

### `tauri.conf.json` (relevant slice)

```json
{
  "bundle": {
    "externalBin": ["binaries/textbased-sidecar"]
  },
  "plugins": {
    "shell": { "sidecar": true, "scope": [{ "name": "binaries/textbased-sidecar", "sidecar": true }] }
  }
}
```

In **dev**, `binaries/textbased-sidecar-<target-triple>` is a small wrapper script that activates `sidecar/.venv` and execs `python -m app.main`. In **prod**, it is the PyInstaller one-folder output renamed to match the target triple. See `docs/setup.md` and `scripts/build-mac.sh` for the wrapper layout.

## Consequences

**Positive**
- One canonical spawn path for both dev and prod.
- Stdout/stderr are streamed into the Tauri log, so sidecar logs land in the same place as Rust logs.
- The `externalBin` mechanism handles macOS code signing of the nested binary at bundle time.

**Negative**
- Requires per-target wrapper scripts (`-x86_64-apple-darwin`, `-aarch64-apple-darwin`, `-x86_64-pc-windows-msvc`). Tauri's external binary contract demands the triple suffix.
- `tauri-plugin-shell` is a separate crate; we have to remember to register the plugin.

## Alternatives considered

- **Spawn directly with `std::process::Command`** — bypasses Tauri's bundling story; we would have to hand-roll signing of the nested binary on macOS. Rejected.
- **Embed Python via PyO3** — heavier than we need; loses the language separation that lets us iterate on the sidecar independently. Rejected.
- **Run sidecar as a separate user-launched daemon** — terrible UX for a single-user desktop app. Rejected.

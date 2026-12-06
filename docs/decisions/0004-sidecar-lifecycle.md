# ADR 0004: Sidecar lifecycle — kill on parent death

**Status:** Accepted
**Date:** 2026-05-03

## Context

`tauri-plugin-shell` does not automatically terminate spawned sidecars when the
parent Tauri process dies. The `CommandChild` returned by `sidecar.spawn()`
releases its handle on Drop without sending any signal — orphaned children get
reparented to launchd (PID 1 on macOS) and keep running.

This is fatal during development: every `cargo tauri dev` iteration would leak
a Python process holding a TCP port, and within a few hot-reload cycles the
machine would have a dozen zombie sidecars listening on random ports.

Tauri 2.x exposes `RunEvent::ExitRequested` and `RunEvent::Exit` callbacks via
`App::run(callback)`, but these only fire on user-initiated window close —
not on `SIGTERM`, `SIGINT`, or `SIGKILL` of the parent.

We need a defense that catches **all** parent-death modes, including hard kills
and crashes.

## Decision

Use **two independent mechanisms** to guarantee the sidecar dies with the parent:

### 1. Rust-side: explicit cleanup on `RunEvent::Exit*`

Store the spawned `CommandChild` in app state (wrapped in `Mutex<Option<…>>`),
and call `child.kill()` from the `RunEvent::ExitRequested | RunEvent::Exit`
callback registered on `App::run`. Handles the common case (user clicks the
close button) deterministically.

```rust
struct SidecarChild(Mutex<Option<CommandChild>>);

// On exit:
if let Some(state) = app.try_state::<SidecarChild>() {
    if let Ok(mut guard) = state.0.lock() {
        if let Some(child) = guard.take() { let _ = child.kill(); }
    }
}
```

### 2. Python-side: parent-watcher thread

Inside the sidecar, a daemon thread polls `os.getppid()` every 500ms. When
the parent process dies, the kernel reparents the child to PID 1 — at which
point `getppid()` returns `1` (or any value other than the original parent).
The watcher then calls `os._exit(0)` immediately.

```python
def _watch_parent_and_exit_on_death() -> None:
    initial_parent = os.getppid()
    while True:
        time.sleep(0.5)
        current_parent = os.getppid()
        if current_parent != initial_parent or current_parent == 1:
            os._exit(0)
```

This catches every hard-kill case the Rust handler misses (`kill -9`, parent
crash, OOM kill, etc.). Maximum leak window is 500ms.

### Critical invariant (learned the hard way)

The watcher **must not** attempt any I/O on `sys.stderr` or `sys.stdout` after
detecting the death. The parent owned both pipes; once it dies, the next write
raises `BrokenPipeError`, which kills the watcher thread before `os._exit` can
fire — leaving the sidecar to live forever as an orphan. Silent bail is the
contract; comment in `main.py` explains why.

## Consequences

**Positive**
- Sidecar dies within ≤500ms of parent death, regardless of how the parent died
  (clean close, SIGTERM, SIGKILL, crash).
- Verified by end-to-end smoke test: `kill -TERM <tauri-pid>` reliably brings
  down the Python sidecar.
- No leaked TCP ports across dev iterations.

**Negative**
- Two independent code paths handle the same concern. Worth it; one path alone
  is not sufficient.
- The watcher polls every 500ms forever — negligible CPU, but it's a busy loop.
  Could switch to `kqueue` PROC_EVENT for a zero-cost notification on macOS,
  but the polling version is portable to Linux/Windows without changes.

## Alternatives considered

- **Process groups (`setpgid`) + signal propagation** — Tauri's plugin-shell
  doesn't expose process group config. Would require a custom spawn path.
- **Linux-only `prctl(PR_SET_PDEATHSIG)`** — not available on macOS.
- **kqueue PROC_EVENT (`EVFILT_PROC`, `NOTE_EXIT` on parent)** — macOS-specific
  optimization. Worth revisiting if the 500ms polling becomes an issue, but
  unlikely.
- **Wrapper script doing the watching instead of Python** — adds another
  process to the chain and another place for bugs. Rejected.

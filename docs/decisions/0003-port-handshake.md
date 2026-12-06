# ADR 0003: Port handshake — Tauri picks, sidecar accepts via `--port`

**Status:** Accepted
**Date:** 2026-05-03

## Context

The Angular WebView talks to the Python sidecar over `http://127.0.0.1:<port>`. Both processes need to agree on the port, and we cannot pick a fixed one (collisions with other software, multiple TextBased instances). Two viable handshakes:

- **(a)** Sidecar picks a free port itself, prints `PORT=NNNN` to stdout. Tauri parses stdout to learn the port.
- **(b)** Tauri picks a free port via the OS, passes it to the sidecar as `--port=NNNN`. Sidecar binds that port.

The original PRD draft suggested (a). It is fragile: any unexpected log line on stdout (PyInstaller startup chatter, third-party warnings, `print()` left behind) breaks the parse. The contract is implicit and easy to violate.

## Decision

Use **(b)**: Tauri reserves a free port and passes it to the sidecar via a `--port` CLI argument.

### Reserving a port (Rust)

```rust
use std::net::TcpListener;

fn reserve_free_port() -> std::io::Result<u16> {
    // Bind to port 0 → OS assigns a free port. Drop the listener immediately,
    // then pass the port to the sidecar. There is a small window in which the
    // OS could reassign it; in practice, sidecar startup is fast enough that
    // we have not seen a collision. If we do, we'll add a retry loop here.
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let port = listener.local_addr()?.port();
    drop(listener);
    Ok(port)
}
```

### Sidecar contract (Python)

```python
# sidecar/app/main.py
import argparse, uvicorn
from fastapi import FastAPI

app = FastAPI(title="textbased-sidecar")

@app.get("/health")
def health(): return {"status": "ok"}

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    args = p.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")
```

### Exposing the port to Angular

A Tauri command `get_sidecar_port` returns the port. Angular calls it once on bootstrap and caches the value in a `SidecarService`:

```ts
// ui/src/app/sidecar.service.ts
import { invoke } from '@tauri-apps/api/core';

@Injectable({ providedIn: 'root' })
export class SidecarService {
  private baseUrl: string | null = null;

  async ready(): Promise<string> {
    if (this.baseUrl) return this.baseUrl;
    const port = await invoke<number>('get_sidecar_port');
    this.baseUrl = `http://127.0.0.1:${port}`;
    return this.baseUrl;
  }
}
```

## Consequences

**Positive**
- Single explicit contract (`--port` arg) that cannot drift due to logging changes.
- Sidecar stdout/stderr is purely for human/log consumption.
- The same path works identically in dev (venv Python) and prod (PyInstaller bundle).
- Easy to unit-test the sidecar by passing `--port` directly from a shell.

**Negative**
- TOCTOU window: between `drop(listener)` and `uvicorn.run(host, port)` the OS could in theory hand the port to another process. In practice this has not been observed; if it ever bites, add a retry loop in `reserve_free_port`.
- Requires the sidecar to fail loudly if the port is already in use (uvicorn does this by default).

## Alternatives considered

- **(a) stdout parsing** — rejected as described above. Implicit contract, fragile to noise.
- **Fixed port (e.g., 47821)** — collisions with other instances or unrelated software; user-hostile.
- **Unix domain sockets / named pipes** — more reliable but adds a per-platform abstraction layer. Not worth it for v1.

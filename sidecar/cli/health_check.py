"""CLI smoke check: spawn the sidecar on a free port, hit /health, print result.

Mirrors the contract that Tauri uses in production. Run from the repo root with
the venv activated:

    python -m sidecar.cli.health_check

This exists so the sidecar can be smoke-tested without launching the full
Tauri+Angular stack.
"""
from __future__ import annotations

import socket
import subprocess
import sys
import time
import urllib.request


def reserve_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    port = reserve_free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "sidecar.app.main", "--port", str(port)],
    )
    try:
        deadline = time.time() + 10
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=1
                ) as resp:
                    print(f"port={port} status={resp.status} body={resp.read().decode()}")
                    return 0
            except Exception as e:  # noqa: BLE001 — best-effort polling
                last_err = e
                time.sleep(0.2)
        print(f"timed out waiting for sidecar; last error: {last_err}", file=sys.stderr)
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())

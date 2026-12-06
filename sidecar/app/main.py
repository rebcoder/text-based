"""TextBased sidecar entry point.

Spawned by the Tauri shell with `--port=NNNN`. Binds 127.0.0.1 only — never
exposed beyond the loopback interface. See docs/decisions/0003-port-handshake.md
for the handshake contract.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import threading
import time

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from sidecar.app.routes import audio_enhance as audio_enhance_routes
from sidecar.app.routes import captions as captions_routes
from sidecar.app.routes import chapters as chapters_routes
from sidecar.app.routes import export as export_routes
from sidecar.app.routes import projects as projects_routes
from sidecar.app.routes import transcribe as transcribe_routes
from sidecar.app.services.projects import migrate_legacy_dirs

logger = logging.getLogger("textbased.sidecar")

app = FastAPI(title="textbased-sidecar", version="0.1.0")
app.include_router(transcribe_routes.router)
app.include_router(audio_enhance_routes.router)
app.include_router(captions_routes.router)
app.include_router(chapters_routes.router)
app.include_router(export_routes.router)
app.include_router(projects_routes.router)

# The loopback bind keeps other machines out, but not the user's own browser:
# any web page can send requests to http://127.0.0.1:<port>. Two guards close
# that door.
#
# 1. Origin allowlist. Browsers attach an Origin header to every cross-origin
#    request that could change state (and to all CORS requests). Only the
#    app's own UI origins are accepted; anything else gets a 403 before it
#    reaches a route. CORSMiddleware alone is not enough: it withholds
#    response headers but still lets the request run.
# 2. Host allowlist. Under DNS rebinding a hostile page becomes same-origin
#    with the sidecar and sends no Origin header, but its Host header is
#    still the attacker's domain.
#
# Requests with no Origin header (the <video>/<img> elements, curl, the CLI)
# are allowed: a process already running as the user is not a boundary this
# app can defend.
ALLOWED_ORIGINS = (
    "tauri://localhost",        # Tauri WebView, macOS / Linux
    "http://tauri.localhost",   # Tauri WebView, Windows
    "https://tauri.localhost",
)
# The Angular dev server, which is where the UI lives under `cargo tauri dev`
# and in the Playwright suite. Accepted only when the sidecar is started with
# --dev: in a normal run, whatever happens to be serving port 4200 on the
# user's machine is not us.
DEV_ORIGINS = (
    "http://localhost:4200",
    "http://127.0.0.1:4200",
)
ALLOWED_HOSTS = ("127.0.0.1", "localhost")

_dev_mode = False


def allowed_origins() -> tuple[str, ...]:
    return ALLOWED_ORIGINS + DEV_ORIGINS if _dev_mode else ALLOWED_ORIGINS


def _dev_aware_cors_origin_regex() -> str:
    # CORSMiddleware is configured once at import time, before --dev is
    # parsed, so it is given every origin we might ever allow. That is safe:
    # LocalOnlyMiddleware sits in front of it and applies the real, current
    # allowlist, so a dev origin in a non-dev run never gets this far.
    return "|".join(re.escape(o) for o in ALLOWED_ORIGINS + DEV_ORIGINS)


class LocalOnlyMiddleware:
    """Reject requests from web origins or hostnames that are not this app."""

    def __init__(self, asgi_app: ASGIApp) -> None:
        self.app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = {k: v for k, v in scope.get("headers", [])}
            origin = headers.get(b"origin", b"").decode("latin-1")
            host = headers.get(b"host", b"").decode("latin-1")
            hostname = host.rsplit(":", 1)[0] if ":" in host else host
            if origin and origin not in allowed_origins():
                await _forbidden(send, "Origin not allowed.")
                return
            if hostname not in ALLOWED_HOSTS:
                await _forbidden(send, "Host not allowed.")
                return
        await self.app(scope, receive, send)


async def _forbidden(send: Send, detail: str) -> None:
    body = ('{"detail": "%s"}' % detail).encode()
    await send({
        "type": "http.response.start",
        "status": 403,
        "headers": [(b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
    })
    await send({"type": "http.response.body", "body": body})


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=_dev_aware_cors_origin_regex(),
    allow_methods=["*"],
    allow_headers=["*"],
)
# Added last so it is outermost and runs before CORS handling.
app.add_middleware(LocalOnlyMiddleware)


def _watch_parent_and_exit_on_death() -> None:
    """Self-terminate when the Tauri parent process dies.

    Tauri's RunEvent::ExitRequested only fires on user-initiated window close,
    not on SIGTERM / SIGKILL / Ctrl-C of the parent. Without this watcher, the
    sidecar would orphan and leak on every dev iteration. On Unix, when the
    parent dies the child is reparented to PID 1 (launchd / init), so a change
    in `os.getppid()` is a reliable signal. Polled every 500ms — cheap.

    Critical: do NOT write to stderr from inside this loop. Once the parent
    dies, our stderr pipe is broken; any write raises BrokenPipeError and
    kills the thread before `os._exit` can fire. Silent bail is the contract.
    """
    initial_parent = os.getppid()
    while True:
        time.sleep(0.5)
        current_parent = os.getppid()
        if current_parent != initial_parent or current_parent == 1:
            os._exit(0)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "textbased-sidecar"}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="textbased-sidecar")
    parser.add_argument(
        "--port",
        type=int,
        required=True,
        help="TCP port to bind on 127.0.0.1 (assigned by the Tauri shell).",
    )
    parser.add_argument(
        "--log-level",
        default="info",
        choices=["critical", "error", "warning", "info", "debug", "trace"],
        help="uvicorn log level (default: info).",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Also accept requests from the Angular dev server on port 4200 "
        "(cargo tauri dev, Playwright). Never set in a packaged build.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    global _dev_mode
    args = parse_args(argv)
    _dev_mode = args.dev
    # "trace" is a uvicorn level; the stdlib has nothing below DEBUG.
    logging.basicConfig(
        level="DEBUG" if args.log_level == "trace" else args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    threading.Thread(
        target=_watch_parent_and_exit_on_death, daemon=True, name="parent-watcher"
    ).start()
    # ADR 0013: a pre-rename install keeps its projects and recent list.
    migrate_legacy_dirs()
    logger.info(
        "starting sidecar on 127.0.0.1:%d (parent pid %d)", args.port, os.getppid()
    )
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=args.port,
        log_level=args.log_level,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

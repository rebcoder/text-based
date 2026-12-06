"""Make sure FFmpeg never outlives the sidecar.

FFmpeg runs in its own session so a cancel can kill its whole group. The cost
is that nothing ties it to us: if the sidecar is killed outright (the Tauri
shell SIGKILLs it on quit, and SIGKILL cannot be caught), an export would keep
encoding for minutes with nobody listening and leave a `.part` file behind.

So the sidecar keeps one tiny helper process, the reaper, connected by a pipe.
We tell it which process groups are running and which scratch paths belong to
them. When the pipe closes, for any reason at all, the reaper kills what is
still registered, deletes those paths, and exits. No signal handler, nothing
the sidecar has to do on its way out.

Unix only (process groups). On other platforms every call is a no-op.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import IO

logger = logging.getLogger("textbased.reaper")

# Runs in the helper. Reads one JSON object per line from stdin:
#   {"op": "add", "pid": 123, "paths": ["/…/out.mp4.part", "/tmp/textbased-export-x"]}
#   {"op": "del", "pid": 123}
# and acts on whatever is left when stdin reaches EOF.
_REAPER_SOURCE = r"""
import json, os, shutil, signal, sys
live = {}
for line in sys.stdin:
    try:
        msg = json.loads(line)
        if msg["op"] == "add":
            live[int(msg["pid"])] = list(msg.get("paths", []))
        elif msg["op"] == "del":
            live.pop(int(msg["pid"]), None)
    except Exception:
        continue
for pid, paths in live.items():
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass
    for p in paths:
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
        except OSError:
            pass
"""

_lock = threading.Lock()
_pipe: IO[str] | None = None


def _ensure_started() -> IO[str] | None:
    global _pipe
    if os.name != "posix":
        return None
    if _pipe is not None and not _pipe.closed:
        return _pipe
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _REAPER_SOURCE],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,   # must survive whatever kills our group
            close_fds=True,
        )
    except OSError as e:
        logger.warning("could not start the reaper helper: %s", e)
        return None
    _pipe = proc.stdin
    return _pipe


def _send(message: dict) -> None:
    with _lock:
        pipe = _ensure_started()
        if pipe is None:
            return
        try:
            pipe.write(json.dumps(message) + "\n")
            pipe.flush()
        except (OSError, ValueError):
            # Helper died; drop the handle so the next call starts a new one.
            globals()["_pipe"] = None


def watch(pid: int, paths: list[Path] | None = None) -> None:
    """Register a process-group leader (started with start_new_session=True)
    and the scratch paths to delete if we die while it is running."""
    _send({"op": "add", "pid": pid, "paths": [str(p) for p in (paths or [])]})


def release(pid: int) -> None:
    """The process finished (or we killed it ourselves); forget it."""
    _send({"op": "del", "pid": pid})

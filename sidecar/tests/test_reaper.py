"""FFmpeg must not outlive the sidecar, even when the sidecar is SIGKILLed.

Runs a stand-in "sidecar" as a real child process, has it register a
long-running child plus a scratch file with the reaper, then kills it with
SIGKILL (which no handler can catch) and checks that both are gone.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="process groups are Unix-only")

REPO_ROOT = Path(__file__).resolve().parents[2]

_FAKE_SIDECAR = """
import subprocess, sys, time
from pathlib import Path
from sidecar.app.services import reaper
child = subprocess.Popen(["sleep", "120"], start_new_session=True)
if sys.argv[2] == "release":
    reaper.watch(child.pid, [Path(sys.argv[1])])
    reaper.release(child.pid)
else:
    reaper.watch(child.pid, [Path(sys.argv[1])])
print(child.pid, flush=True)
time.sleep(120)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); ask ps for its state.
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(out.stdout.strip()) and not out.stdout.strip().startswith("Z")


def _start(part: Path, mode: str) -> tuple[subprocess.Popen, int]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _FAKE_SIDECAR, str(part), mode],
        stdout=subprocess.PIPE, text=True, cwd=str(REPO_ROOT),
    )
    assert proc.stdout is not None
    return proc, int(proc.stdout.readline())


def test_sigkilled_sidecar_takes_its_ffmpeg_and_partial_file_with_it(tmp_path: Path) -> None:
    part = tmp_path / "out.mp4.part"
    part.write_bytes(b"half a video")
    sidecar, child_pid = _start(part, "watch")
    try:
        assert _alive(child_pid)
        sidecar.send_signal(signal.SIGKILL)
        sidecar.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (_alive(child_pid) or part.exists()):
            time.sleep(0.05)
        assert not _alive(child_pid), "child outlived the sidecar"
        assert not part.exists(), "partial output left behind"
    finally:
        try:
            os.kill(child_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_released_process_and_its_files_are_left_alone(tmp_path: Path) -> None:
    # A finished export: its output must survive the sidecar exiting later.
    part = tmp_path / "done.mp4"
    part.write_bytes(b"a finished video")
    sidecar, child_pid = _start(part, "release")
    try:
        sidecar.send_signal(signal.SIGKILL)
        sidecar.wait(timeout=5)
        time.sleep(0.5)
        assert _alive(child_pid)
        assert part.exists()
    finally:
        os.kill(child_pid, signal.SIGKILL)

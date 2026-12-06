"""Shared fixtures for the sidecar test suite.

Goals:
- Tests never touch the user's real `~/TextBased/Projects` or
  `~/Library/Application Support/TextBased/recent.json`. Every test gets
  an isolated temp HOME via `tmp_home`.
- The FastAPI TestClient drives HTTP routes without an actual uvicorn
  process, so no port allocation, no async signal handling.
- A small valid MP4 lives at `samples/test-1.mp4` (already in the repo,
  gitignored, ~60MB). We don't ship a fixture mp4 — tests that need a
  video skip if it's absent. Manual setup step documented in
  `sidecar/tests/README.md`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from sidecar.app import main as sidecar_main
from sidecar.app.services import jobs as jobs_module
from sidecar.app.services import projects as projects_module


REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_MP4 = REPO_ROOT / "samples" / "test-1.mp4"


@pytest.fixture
def tmp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect everything Home-related into a tempdir for the duration
    of a test. Catches both Python (`Path.home`) and the OS-env paths
    that platform-specific code in `projects_service.py` reads.

    We also redirect `default_projects_root` and `app_support_dir`
    explicitly — they cache derived values via direct os.environ
    reads, so just patching Path.home isn't enough on macOS.
    """
    home = tmp_path / "home"
    home.mkdir()

    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("HOME", str(home))
    # Linux XDG var, in case we ever run tests there.
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    # Windows %APPDATA% equivalent — harmless on macOS.
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    return home


@pytest.fixture
def fresh_registry(monkeypatch: pytest.MonkeyPatch) -> jobs_module.JobRegistry:
    """Every test gets a fresh JobRegistry — the production code uses a
    module-level singleton (`_registry`) that we'd otherwise pollute
    across tests. The dependency-injection function `get_registry` is
    rebound to return the new instance."""
    registry = jobs_module.JobRegistry()
    monkeypatch.setattr(jobs_module, "_registry", registry)
    monkeypatch.setattr(jobs_module, "get_registry", lambda: registry)
    # Routes modules import `get_registry` at module load — replace
    # there too so route handlers see the new registry.
    from sidecar.app.routes import transcribe as transcribe_routes_mod
    from sidecar.app.routes import audio_enhance as audio_enhance_routes_mod
    from sidecar.app.routes import export as export_routes_mod
    monkeypatch.setattr(transcribe_routes_mod, "get_registry", lambda: registry)
    monkeypatch.setattr(audio_enhance_routes_mod, "get_registry", lambda: registry)
    monkeypatch.setattr(export_routes_mod, "get_registry", lambda: registry)
    # The export route also tracks in-flight jobs in a module-level dict
    # (concurrency guards, build spec 4f) — clear leftovers from prior tests.
    export_routes_mod._active_exports.clear()
    return registry


@pytest.fixture
def client(tmp_home: Path, fresh_registry: jobs_module.JobRegistry) -> Iterator[TestClient]:
    """FastAPI TestClient with a clean HOME and fresh JobRegistry."""
    # Loopback base_url: the sidecar refuses any other Host (see main.py).
    with TestClient(sidecar_main.app, base_url="http://127.0.0.1") as c:
        yield c


def sample_mp4_or_skip() -> Path:
    """Return the sample mp4 path if present, skip the test if not.
    Used by tests that need real speech footage (transcription quality,
    audio measurements), which a generated clip can't stand in for."""
    if not SAMPLE_MP4.is_file():
        pytest.skip(
            f"sample video missing: {SAMPLE_MP4}. "
            f"Drop a short MP4 there to run integration tests."
        )
    return SAMPLE_MP4


@pytest.fixture(scope="session")
def _generated_mp4(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A 2-second test-pattern MP4 with a tone, made by ffmpeg. Stands in for
    the real sample in tests that only need *a valid video file* (path
    validation, project create, the export and job routes), so a fresh clone
    and CI still exercise them."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("neither samples/test-1.mp4 nor ffmpeg is available")
    out = tmp_path_factory.mktemp("generated") / "generated.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=25",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
         str(out)],
        check=True, timeout=60,
    )
    return out


@pytest.fixture
def sample_mp4(tmp_home: Path, request: pytest.FixtureRequest) -> Path:
    """Copy of the real sample mp4 placed under the test's tmp_home so
    home-scope path validation passes. Tests that just need a valid
    .mp4 path use this; tests checking size/duration use the original
    via `sample_mp4_or_skip()`.

    We hardlink rather than copy — same inode, ~instant, and any
    metadata-only test (stat().st_size) sees the real file's size."""
    src = SAMPLE_MP4 if SAMPLE_MP4.is_file() else request.getfixturevalue("_generated_mp4")
    dest = tmp_home / "test-1.mp4"
    try:
        os.link(src, dest)
    except OSError:
        # Cross-device link fails (rare on a single-disk dev machine);
        # fall back to a copy.
        shutil.copyfile(src, dest)
    return dest

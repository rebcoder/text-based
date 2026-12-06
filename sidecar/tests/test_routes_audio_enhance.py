"""HTTP-boundary tests for the F4 audio-enhance route.

The real ffmpeg afftdn pass is mocked — these tests focus on the route's
concern: job creation, project_id resolution, 404/400/422 contracts, and
the F4-specific side effect: on completion the job writes audio.json with
studio_sound_enabled=True + enhanced_at. The generic job state machine
(cancelling→cancelled, idempotent DELETE) is covered by
test_routes_transcribe.py against the shared registry; here we spot-check
that cancellation reaches the route's handler.

End-to-end enhancement (real ffmpeg) is exercised by
test_audio_enhance_service.py's integration tests and the F4 CLI.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sidecar.app.services.audio_enhance import (
    AudioEnhanceCancelled,
    EnhancementResult,
)


# ---------------------------------------------------------------------------
# Controllable fakes for enhance_audio()
# ---------------------------------------------------------------------------

class FakeEnhanceOk:
    """Posts a few ticks, writes enhanced.wav (the service contract), and
    returns a result. No ffmpeg."""

    async def __call__(self, *, video_path: Path, output_dir: Path, progress_callback, cancel_token):
        for pct in (0.1, 0.6, 1.0):
            progress_callback(pct, f"step {pct}")
            await asyncio.sleep(0.005)
            if cancel_token.is_set():
                raise AudioEnhanceCancelled("Cancelled.")
        enhanced = output_dir / "enhanced.wav"
        enhanced.write_bytes(b"RIFF....WAVE fake")
        return EnhancementResult(
            enhanced_path=enhanced,
            source_duration_seconds=12.5,
            output_duration_seconds=12.5,
            filter_used="afftdn=nr=12:nf=-25",
        )


class FakeEnhanceSlow:
    """Respects cancel_token so the cancellation path can be exercised."""

    async def __call__(self, *, video_path: Path, output_dir: Path, progress_callback, cancel_token):
        deadline = time.monotonic() + 5.0
        progress_callback(0.05, "running")
        while time.monotonic() < deadline:
            if cancel_token.is_set():
                raise AudioEnhanceCancelled("Cancelled.")
            await asyncio.sleep(0.02)
        return EnhancementResult(
            enhanced_path=output_dir / "enhanced.wav",
            source_duration_seconds=0.0, output_duration_seconds=0.0,
            filter_used="afftdn=nr=12:nf=-25",
        )


def _install_fake(monkeypatch, fake) -> None:
    import sidecar.app.routes.audio_enhance as route
    monkeypatch.setattr(route, "enhance_audio", fake)


def _wait_for_job(client: TestClient, job_id: str, *, until, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = client.get(f"/jobs/{job_id}").json()
        if until(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"job {job_id} never reached the expected state; last={last}")


def _make_project(client: TestClient, sample_mp4: Path) -> str:
    r = client.post("/projects", json={"video_path": str(sample_mp4)})
    assert r.status_code == 201, r.json()
    return r.json()["project_id"]


# ---------------------------------------------------------------------------
# POST /jobs/audio-enhance
# ---------------------------------------------------------------------------

class TestPostAudioEnhance:
    def test_creates_queued_job_and_returns_202(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeEnhanceOk())
        pid = _make_project(client, sample_mp4)
        r = client.post("/jobs/audio-enhance", json={"project_id": pid})
        assert r.status_code == 202
        body = r.json()
        assert body["status"] == "queued"
        assert body["project_id"] == pid
        assert isinstance(body["job_id"], str) and len(body["job_id"]) == 12

    def test_unknown_project_returns_404(self, client: TestClient) -> None:
        r = client.post("/jobs/audio-enhance", json={"project_id": "deadbeefdead"})
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    def test_rejects_when_video_deleted_after_create(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        pid = _make_project(client, sample_mp4)
        sample_mp4.unlink()
        r = client.post("/jobs/audio-enhance", json={"project_id": pid})
        assert r.status_code == 400
        assert "not found" in r.json()["detail"].lower()

    def test_missing_project_id_returns_422(self, client: TestClient) -> None:
        r = client.post("/jobs/audio-enhance", json={})
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# Happy path: job completes and persists audio.json
# ---------------------------------------------------------------------------

class TestHappyPath:
    def test_completion_writes_audio_state_and_enables_studio_sound(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeEnhanceOk())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/audio-enhance", json={"project_id": pid},
        ).json()["job_id"]

        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "completed")
        assert final["progress"] == 1.0

        # The job result carries the fresh audio state...
        audio = final["result"]["audio"]
        assert audio["studio_sound_enabled"] is True
        assert audio["enhanced_at"] is not None
        assert audio["filter_used"] == "afftdn=nr=12:nf=-25"

        # ...and it's persisted, so a reload of the project reflects it (F4.8).
        reloaded = client.get(f"/projects/{pid}").json()["audio"]
        assert reloaded["studio_sound_enabled"] is True
        assert reloaded["enhanced_at"] == audio["enhanced_at"]

    def test_progress_grows_monotonically(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeEnhanceOk())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/audio-enhance", json={"project_id": pid},
        ).json()["job_id"]

        seen: list[float] = []
        deadline = time.monotonic() + 3.0
        status = ""
        while time.monotonic() < deadline:
            body = client.get(f"/jobs/{job_id}").json()
            seen.append(body["progress"])
            status = body["status"]
            if status == "completed":
                break
            time.sleep(0.005)
        assert seen == sorted(seen)
        assert status == "completed"


# ---------------------------------------------------------------------------
# Cancellation reaches the route handler
# ---------------------------------------------------------------------------

class TestCancellation:
    def test_delete_running_enhance_transitions_to_cancelled(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeEnhanceSlow())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/audio-enhance", json={"project_id": pid},
        ).json()["job_id"]
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "running")

        assert client.delete(f"/jobs/{job_id}").json()["status"] == "cancelling"
        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")
        assert final["message"] == "Cancelled"

        # Studio Sound stays OFF — a cancelled enhance must not flip the
        # toggle on (export would otherwise reach for a nonexistent file).
        audio = client.get(f"/projects/{pid}").json()["audio"]
        assert audio["studio_sound_enabled"] is False

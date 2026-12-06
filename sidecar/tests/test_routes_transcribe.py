"""HTTP-boundary tests for the transcribe routes.

The actual WhisperX call is mocked — these tests focus on the routes'
concern: job creation, lookup, the cancelling→cancelled state machine,
project_id resolution, and 404/idempotency contracts.

End-to-end transcription (real WhisperX) is exercised by the F1 demo
and `sidecar/cli/verify_whisperx.py`; running it on every pytest run
would take ~50s per test and isn't worth the cost.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.testclient import TestClient

from sidecar.app.services.transcribe import (
    TranscriptionCancelled,
    TranscriptionRejected,
    TranscriptionResult,
)


# ---------------------------------------------------------------------------
# Helpers to install a controllable fake transcribe()
# ---------------------------------------------------------------------------

class FakeTranscribeOk:
    """A fake that posts a few progress ticks then returns a result.
    Pure asyncio — no subprocess, no ffmpeg, no WhisperX."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.calls = 0
        self.last_video_path: Path | None = None

    async def __call__(self, *, video_path: Path, output_dir: Path, progress_callback, cancel_token, language=None):
        self.calls += 1
        self.last_video_path = video_path
        for pct in (0.1, 0.5, 0.9, 1.0):
            progress_callback(pct, f"step {pct}")
            await asyncio.sleep(0.005)
            if cancel_token.is_set():
                raise TranscriptionCancelled("Cancelled.")
        transcript_path = output_dir / "transcript.json"
        transcript_path.write_text('{"language":"en","duration_seconds":1.0,"words":[]}')
        return TranscriptionResult(
            transcript_path=transcript_path,
            language="en",
            duration_seconds=1.0,
            word_count=0,
            filtered_segment_count=0,
        )


class FakeTranscribeRaises:
    """A fake that raises an exception mid-flight — exercises the
    failed-state path."""

    async def __call__(self, *, video_path: Path, output_dir: Path, progress_callback, cancel_token, language=None):
        progress_callback(0.2, "starting")
        await asyncio.sleep(0.005)
        raise RuntimeError("simulated failure: ffmpeg blew up")


class FakeTranscribeSlow:
    """A fake that respects cancel_token. Lets tests cancel a running
    job and verify the state machine flips through CANCELLING →
    CANCELLED. Holds for up to 5s before giving up so a stuck test
    can't deadlock."""

    async def __call__(self, *, video_path: Path, output_dir: Path, progress_callback, cancel_token, language=None):
        deadline = time.monotonic() + 5.0
        progress_callback(0.05, "running")
        while time.monotonic() < deadline:
            if cancel_token.is_set():
                raise TranscriptionCancelled("Cancelled.")
            await asyncio.sleep(0.02)
        # If we reach here, the test failed to cancel — pretend success
        # so the suite doesn't hang.
        return TranscriptionResult(
            transcript_path=output_dir / "transcript.json",
            language="en", duration_seconds=0.0, word_count=0, filtered_segment_count=0,
        )


def _install_fake(monkeypatch, fake):
    """Patch `transcribe` in the route module. The route imports it by
    name at module load, so we patch there (not in the service)."""
    import sidecar.app.routes.transcribe as route
    monkeypatch.setattr(route, "transcribe", fake)


def _wait_for_job(client: TestClient, job_id: str, *, until, timeout: float = 3.0) -> dict:
    """Poll GET /jobs/{id} until the status predicate returns True or
    we hit the timeout. Returns the last seen body."""
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        r = client.get(f"/jobs/{job_id}")
        last = r.json()
        if until(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"job {job_id} never reached the expected state; last={last}")


def _make_project(client: TestClient, sample_mp4: Path) -> str:
    r = client.post("/projects", json={"video_path": str(sample_mp4)})
    assert r.status_code == 201, r.json()
    return r.json()["project_id"]


# ---------------------------------------------------------------------------
# POST /jobs/transcribe
# ---------------------------------------------------------------------------

class TestPostTranscribe:
    def test_creates_queued_job_and_returns_202(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeOk(tmp_path))
        pid = _make_project(client, sample_mp4)
        r = client.post("/jobs/transcribe", json={"project_id": pid})
        assert r.status_code == 202
        body = r.json()
        assert body["status"] == "queued"
        assert body["project_id"] == pid
        assert isinstance(body["job_id"], str) and len(body["job_id"]) == 12

    def test_unknown_project_returns_404(self, client: TestClient) -> None:
        r = client.post("/jobs/transcribe", json={"project_id": "deadbeefdead"})
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    def test_rejects_when_video_was_deleted_after_project_create(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        """We pre-validate at project-create time and re-validate at
        transcribe time — between the two, the video could have moved
        or been deleted. The route catches this with 400."""
        pid = _make_project(client, sample_mp4)
        sample_mp4.unlink()
        r = client.post("/jobs/transcribe", json={"project_id": pid})
        assert r.status_code == 400
        assert "not found" in r.json()["detail"].lower()

    def test_missing_project_id_returns_422(self, client: TestClient) -> None:
        r = client.post("/jobs/transcribe", json={})
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# Happy path: queued → running → completed
# ---------------------------------------------------------------------------

class TestHappyPath:
    def test_runs_to_completion_and_returns_result(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        fake = FakeTranscribeOk(tmp_path)
        _install_fake(monkeypatch, fake)
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]

        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "completed")

        assert final["progress"] == 1.0
        assert final["result"]["language"] == "en"
        assert fake.calls == 1

    def test_progress_grows_monotonically_during_run(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeOk(tmp_path))
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]

        seen_progress: list[float] = []
        deadline = time.monotonic() + 3.0
        last_status = ""
        while time.monotonic() < deadline:
            body = client.get(f"/jobs/{job_id}").json()
            seen_progress.append(body["progress"])
            last_status = body["status"]
            if last_status == "completed":
                break
            time.sleep(0.005)
        # Each successive observation should be >= the previous.
        assert seen_progress == sorted(seen_progress)
        assert last_status == "completed"


# ---------------------------------------------------------------------------
# Failure path: queued → running → failed
# ---------------------------------------------------------------------------

class TestFailurePath:
    def test_unhandled_exception_marks_job_failed_with_error_message(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeRaises())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]

        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "failed")
        assert "RuntimeError" in final["error"]
        assert "ffmpeg blew up" in final["error"]


# ---------------------------------------------------------------------------
# Cancellation state machine: queued → running → cancelling → cancelled
# ---------------------------------------------------------------------------

class TestCancellation:
    def test_delete_flips_to_cancelling_synchronously(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeSlow())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]
        # Wait for the worker task to actually start running so the
        # state transitions from queued → running.
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "running")

        r = client.delete(f"/jobs/{job_id}")
        assert r.status_code == 200
        assert r.json()["status"] == "cancelling"

    def test_eventually_transitions_to_cancelled(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeSlow())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "running")

        client.delete(f"/jobs/{job_id}")
        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")
        assert final["message"] == "Cancelled"

    def test_second_delete_on_cancelling_is_idempotent(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeSlow())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "running")

        first = client.delete(f"/jobs/{job_id}").json()
        assert first["status"] == "cancelling"
        # Second DELETE before the worker finishes draining — also
        # idempotent (doesn't 400, doesn't re-fire SIGTERM).
        second = client.delete(f"/jobs/{job_id}")
        assert second.status_code == 200

    def test_delete_on_terminal_returns_already_terminal(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeOk(tmp_path))
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "completed")

        r = client.delete(f"/jobs/{job_id}")
        assert r.status_code == 200
        assert r.json()["status"] == "completed"
        assert r.json().get("message") == "already terminal"


# ---------------------------------------------------------------------------
# GET /jobs/{id}
# ---------------------------------------------------------------------------

class TestGetJob:
    def test_unknown_job_returns_404(self, client: TestClient) -> None:
        r = client.get("/jobs/deadbeefdead")
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    def test_response_shape_during_run(
        self,
        client: TestClient,
        sample_mp4: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeTranscribeSlow())
        pid = _make_project(client, sample_mp4)
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid},
        ).json()["job_id"]
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "running")

        body = client.get(f"/jobs/{job_id}").json()
        assert set(body.keys()) >= {
            "job_id", "status", "progress", "message", "created_at", "updated_at",
        }
        # Clean up — don't leak the running task into the next test.
        client.delete(f"/jobs/{job_id}")
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")

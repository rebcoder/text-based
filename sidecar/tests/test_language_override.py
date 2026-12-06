"""v1.1 A1 — language override (en/hi/auto) HTTP contracts.

The real WhisperX run is mocked; these tests pin the plumbing: the manifest
stores the preference at create, POST /jobs/transcribe resolves
request-override > manifest > 'auto' and maps 'auto' → None for WhisperX,
and an explicit override becomes the new stored preference. Real-speech
accuracy (especially Hindi) is NOT covered here — see the v1.1 report's
unvalidated items.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sidecar.app.services.transcribe import TranscriptionResult


class FakeTranscribe:
    """Captures the language kwarg; writes the minimal contract file."""

    def __init__(self) -> None:
        self.languages_seen: list[str | None] = []

    async def __call__(self, *, video_path: Path, output_dir: Path,
                       progress_callback, cancel_token, language=None):
        self.languages_seen.append(language)
        progress_callback(1.0, "done")
        await asyncio.sleep(0.005)
        transcript_path = output_dir / "transcript.json"
        transcript_path.write_text(json.dumps({
            "language": language or "en", "duration_seconds": 1.0, "words": [],
        }))
        return TranscriptionResult(
            transcript_path=transcript_path,
            language=language or "en",
            duration_seconds=1.0,
            word_count=0,
            filtered_segment_count=0,
        )


def _install_fake(monkeypatch, fake) -> None:
    import sidecar.app.routes.transcribe as route
    monkeypatch.setattr(route, "transcribe", fake)


def _wait_for_job(client: TestClient, job_id: str, *, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = client.get(f"/jobs/{job_id}").json()
        if last["status"] in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.02)
    pytest.fail(f"job {job_id} never finished; last={last}")


class TestCreateProjectLanguage:
    def test_default_is_auto(self, client: TestClient, sample_mp4: Path) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4)})
        assert r.status_code == 201
        assert r.json()["language"] == "auto"

    def test_language_persisted_in_manifest(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4), "language": "hi"})
        assert r.status_code == 201
        body = r.json()
        assert body["language"] == "hi"
        manifest = json.loads((Path(body["path"]) / "manifest.json").read_text())
        assert manifest["language"] == "hi"
        # And survives a reload through GET.
        assert client.get(f"/projects/{body['project_id']}").json()["language"] == "hi"

    def test_invalid_language_422(self, client: TestClient, sample_mp4: Path) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4), "language": "fr"})
        assert r.status_code == 422


class TestTranscribeLanguage:
    def _project(self, client: TestClient, video: Path, language: str | None = None) -> str:
        payload: dict = {"video_path": str(video)}
        if language is not None:
            payload["language"] = language
        r = client.post("/projects", json=payload)
        assert r.status_code == 201
        return r.json()["project_id"]

    def test_auto_manifest_passes_none_to_whisperx(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake = FakeTranscribe()
        _install_fake(monkeypatch, fake)
        pid = self._project(client, sample_mp4)
        job_id = client.post("/jobs/transcribe", json={"project_id": pid}).json()["job_id"]
        _wait_for_job(client, job_id)
        assert fake.languages_seen == [None]

    def test_manifest_preference_used_when_request_omits(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake = FakeTranscribe()
        _install_fake(monkeypatch, fake)
        pid = self._project(client, sample_mp4, "hi")
        job_id = client.post("/jobs/transcribe", json={"project_id": pid}).json()["job_id"]
        _wait_for_job(client, job_id)
        assert fake.languages_seen == ["hi"]

    def test_request_override_wins_and_updates_manifest(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake = FakeTranscribe()
        _install_fake(monkeypatch, fake)
        pid = self._project(client, sample_mp4)  # manifest: auto
        job_id = client.post(
            "/jobs/transcribe", json={"project_id": pid, "language": "en"},
        ).json()["job_id"]
        _wait_for_job(client, job_id)
        assert fake.languages_seen == ["en"]
        # The override became the stored preference.
        assert client.get(f"/projects/{pid}").json()["language"] == "en"

    def test_invalid_language_422(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        pid = self._project(client, sample_mp4)
        r = client.post("/jobs/transcribe", json={"project_id": pid, "language": "de"})
        assert r.status_code == 422

    def test_pre_a1_manifest_without_language_key_defaults_auto(
        self, client: TestClient, sample_mp4: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fake = FakeTranscribe()
        _install_fake(monkeypatch, fake)
        pid = self._project(client, sample_mp4)
        # Simulate a pre-A1 project: strip the language key from the manifest.
        path = Path(client.get(f"/projects/{pid}").json()["path"]) / "manifest.json"
        manifest = json.loads(path.read_text())
        del manifest["language"]
        path.write_text(json.dumps(manifest))

        body = client.get(f"/projects/{pid}").json()
        assert body["language"] == "auto"
        job_id = client.post("/jobs/transcribe", json={"project_id": pid}).json()["job_id"]
        _wait_for_job(client, job_id)
        assert fake.languages_seen == [None]

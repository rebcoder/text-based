"""HTTP-boundary tests for the F6 export route.

The real ffmpeg pipeline is mocked — these tests focus on the route's
concerns: output_path validation (build spec 2c — every rule gets a
deliberately-invalid case per self-verification duty #9), the 409 overwrite
and concurrency contracts (4f), write_srt derivation from captions.json, and
the 4K source gate. The generic job state machine is covered by
test_routes_transcribe.py against the shared registry; here we spot-check
cancellation and failure surfacing.

End-to-end exports (real ffmpeg) are exercised by the F6 CLI verification
battery and test_export_service.py.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sidecar.app.services.export import (
    ExportCancelled,
    ExportOptions,
    ExportResult,
    SourceInfo,
)


# ---------------------------------------------------------------------------
# Controllable fakes for export_video()
# ---------------------------------------------------------------------------

class FakeExportOk:
    """Posts a few ticks, writes the output file (the service contract), and
    returns a result. Records the options it was called with so tests can
    assert write_srt derivation. No ffmpeg."""

    def __init__(self) -> None:
        self.options_seen: list[ExportOptions] = []

    async def __call__(self, *, project_path: Path, output_path: Path, options,
                       progress_callback, cancel_token):
        self.options_seen.append(options)
        for pct in (0.1, 0.6, 1.0):
            progress_callback(pct, f"step {pct}")
            await asyncio.sleep(0.005)
            if cancel_token.is_set():
                raise ExportCancelled("Export was cancelled.")
        output_path.write_bytes(b"\x00fake-mp4")
        srt_path = None
        if options.write_srt:
            srt_path = output_path.with_suffix(".srt")
            srt_path.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        return ExportResult(
            output_path=output_path, srt_path=srt_path,
            duration_seconds=50.351, kept_seconds=50.351, cut_seconds=12.006,
            width=1920, height=1080,
        )


class FakeExportSlow:
    """Respects cancel_token so cancellation/concurrency paths can be
    exercised while the job is genuinely in flight."""

    async def __call__(self, *, project_path: Path, output_path: Path, options,
                       progress_callback, cancel_token):
        deadline = time.monotonic() + 5.0
        progress_callback(0.05, "Encoding video...")
        while time.monotonic() < deadline:
            if cancel_token.is_set():
                raise ExportCancelled("Export was cancelled.")
            await asyncio.sleep(0.02)
        output_path.write_bytes(b"\x00fake-mp4")
        return ExportResult(
            output_path=output_path, srt_path=None,
            duration_seconds=1.0, kept_seconds=1.0, cut_seconds=0.0,
            width=1920, height=1080,
        )


class FakeExportRaises:
    """The ffmpeg-blew-up path: export_video raises plain RuntimeError."""

    async def __call__(self, *, project_path: Path, output_path: Path, options,
                       progress_callback, cancel_token):
        progress_callback(0.1, "Encoding video...")
        await asyncio.sleep(0.005)
        raise RuntimeError("ffmpeg failed (exit 1). Details: boom")


def _install_fake(monkeypatch, fake) -> None:
    import sidecar.app.routes.export as route
    monkeypatch.setattr(route, "export_video", fake)


def _wait_for_job(client: TestClient, job_id: str, *, until, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = client.get(f"/jobs/{job_id}").json()
        if until(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"job {job_id} never reached the expected state; last={last}")


def _make_project(client: TestClient, video: Path) -> tuple[str, Path]:
    """Create a project AND give it a transcript (exports require one)."""
    r = client.post("/projects", json={"video_path": str(video)})
    assert r.status_code == 201, r.json()
    pid = r.json()["project_id"]
    project_dir = Path(client.get(f"/projects/{pid}").json()["path"])
    (project_dir / "transcript.json").write_text(json.dumps({
        "language": "en",
        "words": [
            {"text": "hello", "start": 0.0, "end": 0.5},
            {"text": "world", "start": 0.6, "end": 1.0},
        ],
    }))
    return pid, project_dir


def _post_export(client: TestClient, pid: str, output: Path, **extra) -> "requests.Response":  # noqa: F821
    return client.post("/jobs/export", json={
        "project_id": pid, "output_path": str(output), **extra,
    })


@pytest.fixture
def out_dir(tmp_home: Path) -> Path:
    d = tmp_home / "exports"
    d.mkdir()
    return d


# ---------------------------------------------------------------------------
# POST /jobs/export — creation basics
# ---------------------------------------------------------------------------

class TestPostExport:
    def test_creates_queued_job_and_returns_202(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportOk())
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, out_dir / "final.mp4")
        assert r.status_code == 202
        body = r.json()
        assert body["status"] == "queued"
        assert body["project_id"] == pid
        assert isinstance(body["job_id"], str) and len(body["job_id"]) == 12

    def test_unknown_project_returns_404(self, client: TestClient, out_dir: Path) -> None:
        r = _post_export(client, "deadbeefdead", out_dir / "final.mp4")
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    def test_untranscribed_project_returns_400(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4)})
        pid = r.json()["project_id"]  # no transcript.json written
        r = _post_export(client, pid, out_dir / "final.mp4")
        assert r.status_code == 400
        assert "transcribed" in r.json()["detail"].lower()

    def test_rejects_when_video_deleted_after_create(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        sample_mp4.unlink()
        r = _post_export(client, pid, out_dir / "final.mp4")
        assert r.status_code == 400
        assert "not found" in r.json()["detail"].lower()

    def test_missing_fields_returns_422(self, client: TestClient) -> None:
        assert client.post("/jobs/export", json={}).status_code == 422

    def test_invalid_option_value_returns_422(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, out_dir / "final.mp4", resolution="8k")
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# output_path validation (build spec 2c — one invalid case per rule)
# ---------------------------------------------------------------------------

class TestOutputPathValidation:
    def test_wrong_extension_rejected(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, out_dir / "final.mov")
        assert r.status_code == 400
        assert ".mp4" in r.json()["detail"]

    def test_traversal_rejected_even_inside_home(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        # Resolves back inside home — rejected anyway: the request *spells*
        # a traversal (build spec 2c: "no .. traversal").
        r = _post_export(client, pid, out_dir / ".." / "exports" / "final.mp4")
        assert r.status_code == 400
        assert "'..'" in r.json()["detail"]

    def test_outside_home_rejected(
        self, client: TestClient, sample_mp4: Path, tmp_path: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        # tmp_path is the PARENT of tmp_home's home dir → outside home scope.
        r = _post_export(client, pid, tmp_path / "escape.mp4")
        assert r.status_code == 400
        assert "home directory" in r.json()["detail"]

    def test_symlink_output_rejected(
        self, client: TestClient, sample_mp4: Path, out_dir: Path, tmp_home: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        target = tmp_home / "real-target.mp4"
        target.write_bytes(b"x")
        link = out_dir / "sneaky.mp4"
        link.symlink_to(target)
        r = _post_export(client, pid, link)
        assert r.status_code == 400
        assert "symlink" in r.json()["detail"].lower()

    def test_missing_parent_dir_rejected(
        self, client: TestClient, sample_mp4: Path, tmp_home: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, tmp_home / "nope" / "final.mp4")
        assert r.status_code == 400
        assert "doesn't exist" in r.json()["detail"]

    def test_unwritable_parent_dir_rejected(
        self, client: TestClient, sample_mp4: Path, tmp_home: Path,
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("running as root — every directory is writable")
        pid, _ = _make_project(client, sample_mp4)
        locked = tmp_home / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            r = _post_export(client, pid, locked / "final.mp4")
            assert r.status_code == 400
            assert "writable" in r.json()["detail"]
        finally:
            locked.chmod(0o700)

    def test_exporting_over_source_video_rejected(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, sample_mp4)
        assert r.status_code == 400
        assert "source video" in r.json()["detail"]

    def test_exporting_over_source_under_another_name_rejected(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        # Same file, different spelling. A hardlink stands in for the
        # Clip.mp4-vs-clip.mp4 case on a case-insensitive volume: a string
        # compare of the two paths says "different", the filesystem says
        # "same file", and force=true would then replace the source.
        pid, _ = _make_project(client, sample_mp4)
        alias = sample_mp4.with_name("alias.mp4")
        os.link(sample_mp4, alias)
        r = _post_export(client, pid, alias, force=True)
        assert r.status_code == 400
        assert "source video" in r.json()["detail"]


# ---------------------------------------------------------------------------
# 409s: overwrite confirmation (3f) + concurrency (4f)
# ---------------------------------------------------------------------------

class TestOverwrite:
    def test_existing_file_returns_409_without_force(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        pid, _ = _make_project(client, sample_mp4)
        existing = out_dir / "final.mp4"
        existing.write_bytes(b"old")
        r = _post_export(client, pid, existing)
        assert r.status_code == 409
        assert "force" in r.json()["detail"]

    def test_force_true_replaces_existing_file(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportOk())
        pid, _ = _make_project(client, sample_mp4)
        existing = out_dir / "final.mp4"
        existing.write_bytes(b"old")
        r = _post_export(client, pid, existing, force=True)
        assert r.status_code == 202
        _wait_for_job(client, r.json()["job_id"], until=lambda b: b["status"] == "completed")
        assert existing.read_bytes() == b"\x00fake-mp4"

    def test_existing_unrelated_srt_needs_force_in_srt_mode(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # New MP4 name, but talk.srt is already there (someone else's
        # subtitles). SRT-sidecar mode would overwrite it: ask first.
        _install_fake(monkeypatch, FakeExportOk())
        pid, project_dir = _make_project(client, sample_mp4)
        (project_dir / "captions.json").write_text(json.dumps({
            "burn_in": False,
            "segments": [{"start_ms": 0, "end_ms": 500, "word_indices": [0]}],
        }))
        srt = out_dir / "talk.srt"
        srt.write_text("not ours")
        r = _post_export(client, pid, out_dir / "talk.mp4")
        assert r.status_code == 409
        assert "force=true" in r.json()["detail"]
        assert "talk.srt" in r.json()["detail"]
        assert srt.read_text() == "not ours"
        assert _post_export(client, pid, out_dir / "talk.mp4", force=True).status_code == 202

    def test_existing_srt_is_no_obstacle_when_no_srt_will_be_written(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # SRT mode but no captions: nothing gets written, so nothing to confirm.
        _install_fake(monkeypatch, FakeExportOk())
        pid, project_dir = _make_project(client, sample_mp4)
        (project_dir / "captions.json").write_text(
            json.dumps({"burn_in": False, "segments": []})
        )
        (out_dir / "talk.srt").write_text("not ours")
        assert _post_export(client, pid, out_dir / "talk.mp4").status_code == 202


class TestBurnInScriptGate:
    def _hindi_project(self, client: TestClient, video: Path, *, burn_in: bool) -> str:
        pid, project_dir = _make_project(client, video)
        (project_dir / "transcript.json").write_text(json.dumps({
            "language": "hi",
            "words": [{"text": "\u0928\u092e\u0938\u094d\u0924\u0947", "start": 0.0, "end": 0.5}],
        }))
        (project_dir / "captions.json").write_text(json.dumps({
            "burn_in": burn_in, "segments": [{"start_ms": 0, "end_ms": 500, "word_indices": [0]}],
        }))
        return pid

    def test_devanagari_burn_in_rejected_with_way_out(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        pid = self._hindi_project(client, sample_mp4, burn_in=True)
        r = _post_export(client, pid, out_dir / "final.mp4")
        assert r.status_code == 400
        assert "Burn-in captions" in r.json()["detail"]

    def test_script_gate_answers_before_the_overwrite_prompt(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
    ) -> None:
        # Otherwise the user confirms an overwrite and only then learns the
        # export was never possible.
        pid = self._hindi_project(client, sample_mp4, burn_in=True)
        existing = out_dir / "final.mp4"
        existing.write_bytes(b"old")
        assert _post_export(client, pid, existing).status_code == 400

    def test_devanagari_srt_sidecar_allowed(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportOk())
        pid = self._hindi_project(client, sample_mp4, burn_in=False)
        assert _post_export(client, pid, out_dir / "final.mp4").status_code == 202


class TestConcurrency:
    def _second_video(self, tmp_home: Path, sample_mp4: Path, name: str) -> Path:
        dest = tmp_home / name
        os.link(sample_mp4, dest)
        return dest

    def test_second_export_for_same_project_409(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportSlow())
        pid, _ = _make_project(client, sample_mp4)
        r1 = _post_export(client, pid, out_dir / "a.mp4")
        assert r1.status_code == 202
        job_id = r1.json()["job_id"]
        try:
            r2 = _post_export(client, pid, out_dir / "b.mp4")
            assert r2.status_code == 409
            assert "in progress" in r2.json()["detail"]
        finally:
            client.delete(f"/jobs/{job_id}")
            _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")

    def test_third_concurrent_export_sidecar_wide_409(
        self, client: TestClient, sample_mp4: Path, out_dir: Path, tmp_home: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportSlow())
        pids = [_make_project(client, sample_mp4)[0]]
        for i, name in enumerate(["v2.mp4", "v3.mp4"]):
            pids.append(_make_project(client, self._second_video(tmp_home, sample_mp4, name))[0])

        started: list[str] = []
        try:
            for i in range(2):
                r = _post_export(client, pids[i], out_dir / f"out{i}.mp4")
                assert r.status_code == 202, r.json()
                started.append(r.json()["job_id"])
            r3 = _post_export(client, pids[2], out_dir / "out2.mp4")
            assert r3.status_code == 409
            assert "already running" in r3.json()["detail"]
        finally:
            for jid in started:
                client.delete(f"/jobs/{jid}")
            for jid in started:
                _wait_for_job(client, jid, until=lambda b: b["status"] == "cancelled")

    def test_two_projects_same_output_path_409(
        self, client: TestClient, sample_mp4: Path, out_dir: Path, tmp_home: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportSlow())
        pid1, _ = _make_project(client, sample_mp4)
        pid2, _ = _make_project(client, self._second_video(tmp_home, sample_mp4, "v2.mp4"))
        shared = out_dir / "same.mp4"
        r1 = _post_export(client, pid1, shared)
        assert r1.status_code == 202
        job_id = r1.json()["job_id"]
        try:
            r2 = _post_export(client, pid2, shared)
            assert r2.status_code == 409
            assert "already writing" in r2.json()["detail"]
        finally:
            client.delete(f"/jobs/{job_id}")
            _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")

    def test_case_and_unicode_variant_output_collide_409(
        self, client: TestClient, sample_mp4: Path, out_dir: Path, tmp_home: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Review #10: on a case-insensitive/normalizing FS, final.mp4 and
        # Final.mp4 (and NFC/NFD café.mp4) are one physical file — two
        # concurrent exports to them must still 409, not silently share a
        # .part. The route normalizes the comparison key.
        _install_fake(monkeypatch, FakeExportSlow())
        pid1, _ = _make_project(client, sample_mp4)
        pid2, _ = _make_project(client, self._second_video(tmp_home, sample_mp4, "v2.mp4"))
        r1 = _post_export(client, pid1, out_dir / "final.mp4")
        assert r1.status_code == 202
        job_id = r1.json()["job_id"]
        try:
            r2 = _post_export(client, pid2, out_dir / "Final.mp4")
            assert r2.status_code == 409
            assert "already writing" in r2.json()["detail"]
        finally:
            client.delete(f"/jobs/{job_id}")
            _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")

    def test_slot_freed_after_completion(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportOk())
        pid, _ = _make_project(client, sample_mp4)
        r1 = _post_export(client, pid, out_dir / "final.mp4")
        _wait_for_job(client, r1.json()["job_id"], until=lambda b: b["status"] == "completed")
        # Same project again, overwriting its own previous output → allowed.
        r2 = _post_export(client, pid, out_dir / "final.mp4", force=True)
        assert r2.status_code == 202
        _wait_for_job(client, r2.json()["job_id"], until=lambda b: b["status"] == "completed")


# ---------------------------------------------------------------------------
# write_srt derivation (single source of truth: captions.json burn_in)
# ---------------------------------------------------------------------------

class TestWriteSrtDerivation:
    @pytest.mark.parametrize("captions,expected", [
        (None, False),                                   # no captions.json → burn-in default
        ({"burn_in": True, "segments": []}, False),      # burn-in on → no SRT
        ({"burn_in": False, "segments": []}, True),      # burn-in off → SRT sidecar
    ])
    def test_derives_from_captions_json(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch, captions, expected,
    ) -> None:
        fake = FakeExportOk()
        _install_fake(monkeypatch, fake)
        pid, project_dir = _make_project(client, sample_mp4)
        if captions is not None:
            (project_dir / "captions.json").write_text(json.dumps(captions))
        r = _post_export(client, pid, out_dir / "final.mp4")
        _wait_for_job(client, r.json()["job_id"], until=lambda b: b["status"] == "completed")
        assert len(fake.options_seen) == 1
        assert fake.options_seen[0].write_srt is expected


# ---------------------------------------------------------------------------
# 4K source gate (route-level 400 before the job exists)
# ---------------------------------------------------------------------------

class Test4KGate:
    def _fake_probe(self, monkeypatch, height: int) -> None:
        import sidecar.app.routes.export as route
        monkeypatch.setattr(
            route, "probe_source",
            lambda p: SourceInfo(width=height * 16 // 9, height=height,
                                 duration_ms=60_000, has_audio=True),
        )

    def test_4k_from_1080p_source_rejected(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._fake_probe(monkeypatch, 1080)
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, out_dir / "final.mp4", resolution="4k")
        assert r.status_code == 400
        assert "4K" in r.json()["detail"]

    def test_4k_from_1440p_source_accepted(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._fake_probe(monkeypatch, 1440)
        _install_fake(monkeypatch, FakeExportOk())
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, out_dir / "final.mp4", resolution="4k")
        assert r.status_code == 202
        _wait_for_job(client, r.json()["job_id"], until=lambda b: b["status"] == "completed")


# ---------------------------------------------------------------------------
# Job lifecycle: completion payload, cancellation, failure surfacing
# ---------------------------------------------------------------------------

class TestLifecycle:
    def test_completion_carries_export_result(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportOk())
        pid, _ = _make_project(client, sample_mp4)
        r = _post_export(client, pid, out_dir / "final.mp4")
        final = _wait_for_job(client, r.json()["job_id"], until=lambda b: b["status"] == "completed")
        assert final["progress"] == 1.0
        result = final["result"]
        assert result["output_path"] == str(out_dir / "final.mp4")
        assert result["srt_path"] is None
        assert result["duration_seconds"] == 50.351
        assert result["cut_seconds"] == 12.006
        assert (result["width"], result["height"]) == (1920, 1080)

    def test_delete_running_export_transitions_to_cancelled(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportSlow())
        pid, _ = _make_project(client, sample_mp4)
        job_id = _post_export(client, pid, out_dir / "final.mp4").json()["job_id"]
        _wait_for_job(client, job_id, until=lambda b: b["status"] == "running")

        assert client.delete(f"/jobs/{job_id}").json()["status"] == "cancelling"
        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "cancelled")
        assert final["message"] == "Cancelled"
        assert not (out_dir / "final.mp4").exists()

    def test_runtime_error_surfaces_as_failed_with_detail(
        self, client: TestClient, sample_mp4: Path, out_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_fake(monkeypatch, FakeExportRaises())
        pid, _ = _make_project(client, sample_mp4)
        job_id = _post_export(client, pid, out_dir / "final.mp4").json()["job_id"]
        final = _wait_for_job(client, job_id, until=lambda b: b["status"] == "failed")
        assert "ffmpeg failed" in final["error"]
        assert final["message"] == "Failed"

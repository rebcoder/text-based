"""HTTP-boundary tests for the project routes.

Drives the actual FastAPI app via TestClient — no uvicorn, no async
signal handling. The `client` fixture in conftest installs a clean
tmp $HOME so we never touch the user's real `~/TextBased`.

Covers:
- POST /projects validation chain (existence → is_file → home-scope →
  extension → size → duration, ordered most-specific-first)
- POST /projects success path (creates .ccproj, populates manifest)
- GET /projects/{id} + GET /projects/recent
- PUT /projects/{id}/edits round-trip + 404 + idempotency
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# POST /projects — validation matrix
# ---------------------------------------------------------------------------

class TestPostProjectsValidation:
    def test_missing_file_returns_400_file_not_found(self, client: TestClient, tmp_home: Path) -> None:
        r = client.post("/projects", json={"video_path": str(tmp_home / "nope.mp4")})
        assert r.status_code == 400
        assert "not found" in r.json()["detail"].lower()

    def test_directory_returns_400_not_a_file(self, client: TestClient, tmp_home: Path) -> None:
        d = tmp_home / "a-directory"
        d.mkdir()
        r = client.post("/projects", json={"video_path": str(d)})
        assert r.status_code == 400
        assert "not a file" in r.json()["detail"].lower()

    def test_outside_home_returns_400(self, client: TestClient) -> None:
        r = client.post("/projects", json={"video_path": "/etc/passwd"})
        assert r.status_code == 400
        assert "home directory" in r.json()["detail"].lower()

    def test_wrong_extension_returns_400(self, client: TestClient, tmp_home: Path) -> None:
        wav = tmp_home / "audio.wav"
        wav.write_bytes(b"fake")
        r = client.post("/projects", json={"video_path": str(wav)})
        assert r.status_code == 400
        assert "MP4 and MOV" in r.json()["detail"]

    def test_empty_path_returns_400(self, client: TestClient) -> None:
        r = client.post("/projects", json={"video_path": ""})
        assert r.status_code == 400
        # Could match "required" or "must be under" — either is acceptable.

    def test_missing_video_path_field_returns_422(self, client: TestClient) -> None:
        # Pydantic validation, not our domain validation.
        r = client.post("/projects", json={})
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# POST /projects — success path
# ---------------------------------------------------------------------------

class TestPostProjectsSuccess:
    def test_returns_201_with_full_project_response(self, client: TestClient, sample_mp4: Path) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4)})
        assert r.status_code == 201, r.json()
        body = r.json()
        assert set(body.keys()) >= {
            "project_id", "path", "video_path",
            "created_at", "updated_at",
            "transcript", "edits",
        }
        assert body["video_path"] == str(sample_mp4)
        assert body["transcript"] is None  # not transcribed yet
        assert body["edits"] == {"version": 1, "cuts": [], "textOverrides": {}}

    def test_creates_ccproj_on_disk(self, client: TestClient, sample_mp4: Path) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4)})
        proj_path = Path(r.json()["path"])
        assert proj_path.is_dir()
        assert (proj_path / "manifest.json").is_file()
        assert (proj_path / "edits.json").is_file()
        assert (proj_path / "thumbnails").is_dir()

    def test_adds_to_recent_list(self, client: TestClient, sample_mp4: Path) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4)})
        pid = r.json()["project_id"]
        recent = client.get("/projects/recent").json()
        assert any(e["project_id"] == pid for e in recent["items"])


# ---------------------------------------------------------------------------
# GET /projects/{id}
# ---------------------------------------------------------------------------

class TestGetProject:
    def test_returns_404_for_unknown(self, client: TestClient) -> None:
        r = client.get("/projects/deadbeefdead")
        assert r.status_code == 404
        assert "not found" in r.json()["detail"].lower()

    def test_returns_full_response_for_known(self, client: TestClient, sample_mp4: Path) -> None:
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        r = client.get(f"/projects/{pid}")
        assert r.status_code == 200
        assert r.json()["project_id"] == pid

    def test_bumps_last_opened_at_on_read(self, client: TestClient, sample_mp4: Path) -> None:
        """GET acts as "open this project" from the UI's perspective —
        bumping last_opened_at keeps the recent list usefully ordered."""
        import time
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        first_recent = client.get("/projects/recent").json()["items"]
        first_ts = next(e["last_opened_at"] for e in first_recent if e["project_id"] == pid)
        time.sleep(0.02)
        client.get(f"/projects/{pid}")
        second_recent = client.get("/projects/recent").json()["items"]
        second_ts = next(e["last_opened_at"] for e in second_recent if e["project_id"] == pid)
        assert second_ts > first_ts


# ---------------------------------------------------------------------------
# GET /projects/recent
# ---------------------------------------------------------------------------

class TestGetRecent:
    def test_empty_initially(self, client: TestClient) -> None:
        r = client.get("/projects/recent")
        assert r.status_code == 200
        assert r.json() == {"items": []}

    def test_envelope_shape(self, client: TestClient, sample_mp4: Path) -> None:
        """The response is `{"items": [...]}` not a bare list, so we
        can add cursor/total later without breaking clients."""
        client.post("/projects", json={"video_path": str(sample_mp4)})
        r = client.get("/projects/recent")
        body = r.json()
        assert "items" in body
        assert isinstance(body["items"], list)

    def test_orders_most_recent_first(self, client: TestClient, sample_mp4: Path) -> None:
        a = client.post("/projects", json={"video_path": str(sample_mp4)}).json()["project_id"]
        b = client.post("/projects", json={"video_path": str(sample_mp4)}).json()["project_id"]
        items = client.get("/projects/recent").json()["items"]
        # `b` was created later, so it sits first.
        assert items[0]["project_id"] == b
        assert items[1]["project_id"] == a


# ---------------------------------------------------------------------------
# PUT /projects/{id}/edits — F2 Phase 4 autosave target
# ---------------------------------------------------------------------------

class TestPutEdits:
    def test_round_trips_via_get(self, client: TestClient, sample_mp4: Path) -> None:
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        payload = {
            "version": 1,
            "cuts": [
                {"id": "abc", "startIdx": 5, "endIdx": 7, "reason": "manual", "createdAt": "2026-05-11T22:00:00Z"},
            ],
            "textOverrides": {"42": "edited"},
        }
        r = client.put(f"/projects/{pid}/edits", json=payload)
        assert r.status_code == 200
        assert r.json()["status"] == "saved"
        loaded = client.get(f"/projects/{pid}").json()["edits"]
        assert loaded == payload

    def test_404_for_unknown_project(self, client: TestClient) -> None:
        r = client.put("/projects/deadbeefdead/edits", json={"version": 1, "cuts": [], "textOverrides": {}})
        assert r.status_code == 404

    def test_overwrites_previous_edits(self, client: TestClient, sample_mp4: Path) -> None:
        """The route is a full-replace, not a merge — saving an empty
        edits payload over a populated one truly empties it. F2's
        debounced autosave relies on this."""
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        client.put(f"/projects/{pid}/edits", json={
            "version": 1,
            "cuts": [{"id": "x", "startIdx": 0, "endIdx": 1, "reason": "manual", "createdAt": "t"}],
            "textOverrides": {},
        })
        client.put(f"/projects/{pid}/edits", json={"version": 1, "cuts": [], "textOverrides": {}})
        body = client.get(f"/projects/{pid}").json()
        assert body["edits"]["cuts"] == []

    def test_persists_across_requests(self, client: TestClient, sample_mp4: Path, tmp_home: Path) -> None:
        """The save isn't in-memory only — it lands on disk and survives
        until the file is deleted."""
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        client.put(f"/projects/{pid}/edits", json={
            "version": 1,
            "cuts": [{"id": "y", "startIdx": 0, "endIdx": 1, "reason": "manual", "createdAt": "t"}],
            "textOverrides": {"7": "hi"},
        })

        # Read edits.json from disk directly — bypasses the route.
        proj_path = Path(client.get(f"/projects/{pid}").json()["path"])
        on_disk = json.loads((proj_path / "edits.json").read_text())
        assert on_disk["cuts"][0]["id"] == "y"
        assert on_disk["textOverrides"] == {"7": "hi"}


# ---------------------------------------------------------------------------
# F3 — filler routes (Phase 2c-d)
# ---------------------------------------------------------------------------

def _seed_transcript(client: TestClient, sample_mp4: Path, words: list[dict]) -> tuple[str, Path]:
    """Create a project and write a hand-built transcript.json directly
    onto disk so we don't need to actually run WhisperX in these tests."""
    pid = client.post("/projects", json={"video_path": str(sample_mp4)}).json()["project_id"]
    proj_path = Path(client.get(f"/projects/{pid}").json()["path"])
    (proj_path / "transcript.json").write_text(json.dumps({
        "language": "en",
        "duration_seconds": (len(words) * 0.2),
        "words": words,
    }))
    return pid, proj_path


def _word(text: str, idx: int) -> dict:
    return {"text": text, "start": idx * 0.2, "end": idx * 0.2 + 0.15, "confidence": 0.95}


def _make_project(client: TestClient, sample_mp4: Path) -> str:
    r = client.post("/projects", json={"video_path": str(sample_mp4)})
    assert r.status_code == 201, r.json()
    return r.json()["project_id"]


class TestGetIncludesFillers:
    def test_new_project_has_default_fillers_payload(self, client: TestClient, sample_mp4: Path) -> None:
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        fillers = client.get(f"/projects/{pid}").json()["fillers"]
        assert fillers == {
            "version": 1,
            "detected_at": None,
            "filler_list_used": [],
            "matches": [],
        }


class TestPutFillers:
    def test_round_trips_via_get(self, client: TestClient, sample_mp4: Path) -> None:
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        payload = {
            "version": 1,
            "detected_at": "2026-05-22T12:00:00+00:00",
            "filler_list_used": ["um", "uh"],
            "matches": [
                {
                    "id": "f1", "word_ids": [3], "phrase": "um",
                    "confidence": 0.9, "start_ms": 600, "end_ms": 750,
                    "accepted": True,
                },
            ],
        }
        r = client.put(f"/projects/{pid}/fillers", json=payload)
        assert r.status_code == 200
        assert r.json()["status"] == "saved"
        assert client.get(f"/projects/{pid}").json()["fillers"] == payload

    def test_404_for_unknown_project(self, client: TestClient) -> None:
        r = client.put(
            "/projects/deadbeefdead/fillers",
            json={"version": 1, "detected_at": None, "filler_list_used": [], "matches": []},
        )
        assert r.status_code == 404

    def test_accepted_flag_persists_independently_per_match(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        """Phase 3d flow: user opens the modal, accepts one filler,
        rejects another. The PUT writes both decisions. The next GET
        must reflect both — not coalesce or drop either."""
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        payload = {
            "version": 1,
            "detected_at": "t",
            "filler_list_used": ["um", "uh"],
            "matches": [
                {"id": "f1", "word_ids": [0], "phrase": "um", "confidence": 0.9, "start_ms": 0, "end_ms": 100, "accepted": True},
                {"id": "f2", "word_ids": [5], "phrase": "uh", "confidence": 0.9, "start_ms": 1000, "end_ms": 1100, "accepted": False},
            ],
        }
        client.put(f"/projects/{pid}/fillers", json=payload)
        got = client.get(f"/projects/{pid}").json()["fillers"]["matches"]
        assert [m["accepted"] for m in got] == [True, False]


class TestPostDetectFillers:
    def test_404_for_unknown_project(self, client: TestClient) -> None:
        r = client.post("/projects/deadbeefdead/fillers/detect")
        assert r.status_code == 404

    def test_400_when_no_transcript_yet(self, client: TestClient, sample_mp4: Path) -> None:
        """Project just created, transcription hasn't run — detect
        should reject with a user-actionable message."""
        pid = client.post(
            "/projects", json={"video_path": str(sample_mp4)},
        ).json()["project_id"]
        r = client.post(f"/projects/{pid}/fillers/detect")
        assert r.status_code == 400
        assert "transcribed" in r.json()["detail"].lower()

    def test_detection_runs_and_persists(self, client: TestClient, sample_mp4: Path) -> None:
        """Plant a transcript with one v1.0-detectable tic ("actually"),
        call detect, confirm fillers.json now reflects the match. Each
        match should get an id + accepted=None."""
        words = [
            _word("today", 0), _word("actually", 1), _word("I", 2),
            _word("wanted", 3), _word("to", 4), _word("speak", 5),
        ]
        pid, proj_path = _seed_transcript(client, sample_mp4, words)

        r = client.post(f"/projects/{pid}/fillers/detect")
        assert r.status_code == 200
        body = r.json()
        assert body["detected_at"] is not None
        assert len(body["matches"]) == 1
        m = body["matches"][0]
        assert m["phrase"] == "actually"
        assert m["word_ids"] == [1]
        assert m["accepted"] is None
        assert len(m["id"]) == 12  # secrets.token_hex(6)

        # On-disk fillers.json reflects the same payload.
        disk = json.loads((proj_path / "fillers.json").read_text())
        assert disk["matches"][0]["phrase"] == "actually"

    def test_detection_uses_active_settings_filler_list(
        self, client: TestClient, sample_mp4: Path, tmp_home: Path,
    ) -> None:
        """If the user's settings.json excludes `actually` from the
        filler list, a content `actually` should no longer be flagged
        — the F3 escape hatch we documented during Phase 1."""
        from sidecar.app.services.settings import settings_path
        # Trimmed list — no actually/basically/literally.
        trimmed = ["um", "uh", "ah", "er", "hmm", "like", "so", "you know", "i mean"]
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "version": 1,
            "fillers": {"english": trimmed, "hindi": []},
        }))

        # Transcript that would have triggered `actually` under defaults.
        words = [
            _word("the", 0), _word("API", 1), _word("is", 2), _word("what", 3),
            _word("actually", 4), _word("matters", 5),
        ]
        pid, _ = _seed_transcript(client, sample_mp4, words)
        body = client.post(f"/projects/{pid}/fillers/detect").json()

        assert "actually" not in body["filler_list_used"]
        assert all(m["phrase"] != "actually" for m in body["matches"])

    def test_redetection_replaces_previous_accepted_state(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        """v1 design: re-detection wipes prior accepted/rejected
        decisions. The F3 prompt accepts this — preserving state across
        rule changes is a v1.1 concern."""
        words = [_word("actually", 0), _word("hi", 1)]
        pid, _ = _seed_transcript(client, sample_mp4, words)

        first = client.post(f"/projects/{pid}/fillers/detect").json()
        # User accepts the only filler.
        first["matches"][0]["accepted"] = True
        client.put(f"/projects/{pid}/fillers", json=first)
        assert client.get(f"/projects/{pid}").json()["fillers"]["matches"][0]["accepted"] is True

        # Re-detect — accepted state is reset to None.
        second = client.post(f"/projects/{pid}/fillers/detect").json()
        assert second["matches"][0]["accepted"] is None


# ---------------------------------------------------------------------------
# F4 — PUT /projects/{id}/audio (Studio Sound toggle)
# ---------------------------------------------------------------------------

class TestPutAudio:
    def test_new_project_has_studio_sound_off(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _make_project(client, sample_mp4)
        audio = client.get(f"/projects/{pid}").json()["audio"]
        assert audio["studio_sound_enabled"] is False
        assert audio["enhanced_at"] is None

    def test_toggle_on_round_trips_via_get(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _make_project(client, sample_mp4)
        r = client.put(f"/projects/{pid}/audio", json={"enabled": True})
        assert r.status_code == 200
        assert r.json()["audio"]["studio_sound_enabled"] is True
        assert client.get(f"/projects/{pid}").json()["audio"]["studio_sound_enabled"] is True

    def test_toggle_off_preserves_enhanced_metadata(self, client: TestClient, sample_mp4: Path) -> None:
        """Turning Studio Sound off must NOT erase the cached enhanced.wav
        metadata — the user can flip it back on without re-running the job."""
        pid = _make_project(client, sample_mp4)
        # Simulate a prior completed enhance by writing audio.json directly.
        from sidecar.app.services.projects import load_project, write_audio
        project = load_project(pid)
        write_audio(project, {
            "version": 1, "studio_sound_enabled": True,
            "enhanced_at": "2026-06-22T00:00:00+00:00",
            "filter_used": "afftdn=nr=12:nf=-25",
            "source_duration_seconds": 12.5, "output_duration_seconds": 12.5,
        })

        client.put(f"/projects/{pid}/audio", json={"enabled": False})
        audio = client.get(f"/projects/{pid}").json()["audio"]
        assert audio["studio_sound_enabled"] is False
        # Metadata survives the toggle-off (F4.7 — original used for export,
        # but the enhanced artifact stays available for re-enable).
        assert audio["enhanced_at"] == "2026-06-22T00:00:00+00:00"
        assert audio["filter_used"] == "afftdn=nr=12:nf=-25"

    def test_404_for_unknown_project(self, client: TestClient) -> None:
        r = client.put("/projects/deadbeefdead/audio", json={"enabled": True})
        assert r.status_code == 404

    def test_missing_enabled_field_returns_422(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _make_project(client, sample_mp4)
        r = client.put(f"/projects/{pid}/audio", json={})
        assert r.status_code == 422

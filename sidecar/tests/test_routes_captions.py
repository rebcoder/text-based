"""HTTP-boundary tests for the F5 caption routes.

Captions generate synchronously (no jobs), so these drive the real
generation through the TestClient against a hand-seeded transcript.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient


def _seed_project_with_transcript(client: TestClient, sample_mp4: Path, n_words: int = 12) -> str:
    """Create a project and write a contiguous-words transcript.json (no
    pauses, so grouping is driven purely by word-count caps — predictable
    counts: Default → 4s, Editorial → 8s)."""
    pid = client.post("/projects", json={"video_path": str(sample_mp4)}).json()["project_id"]
    proj_path = Path(client.get(f"/projects/{pid}").json()["path"])
    words = []
    t = 0.0
    for i in range(n_words):
        words.append({"text": f"w{i}", "start": round(t, 3), "end": round(t + 0.1, 3), "confidence": 0.9})
        t += 0.2  # 100ms gap < 300ms, so no pause breaks
    (proj_path / "transcript.json").write_text(json.dumps({
        "language": "en", "duration_seconds": t, "words": words,
    }))
    return pid


class TestGetCaptions:
    def test_auto_generates_on_first_read(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4, n_words=12)
        body = client.get(f"/projects/{pid}/captions").json()
        assert body["style"] == "default"
        assert body["burn_in"] is True
        # 12 contiguous words, Default caps at 4 → 3 segments.
        assert len(body["segments"]) == 3
        assert body["segments"][0]["word_ids"] == [0, 1, 2, 3]
        assert body["segments"][0]["edited_text"] is None
        # Style rendering hints ride along for the UI.
        assert body["style_meta"]["id"] == "default"
        assert "font_family" in body["style_meta"]["rendering"]

    def test_no_transcript_returns_empty_segments(self, client: TestClient, sample_mp4: Path) -> None:
        pid = client.post("/projects", json={"video_path": str(sample_mp4)}).json()["project_id"]
        body = client.get(f"/projects/{pid}/captions").json()
        assert body["segments"] == []

    def test_persists_generated_segments(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4)
        first = client.get(f"/projects/{pid}/captions").json()["segments"]
        # Second read returns the same persisted segments (ids stable).
        second = client.get(f"/projects/{pid}/captions").json()["segments"]
        assert [s["id"] for s in first] == [s["id"] for s in second]

    def test_404_unknown_project(self, client: TestClient) -> None:
        assert client.get("/projects/deadbeefdead/captions").status_code == 404


class TestStyleChange:
    def test_style_change_regenerates_with_new_grouping(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4, n_words=12)
        client.get(f"/projects/{pid}/captions")  # default first
        body = client.put(f"/projects/{pid}/captions/style", json={"style": "editorial"}).json()
        assert body["style"] == "editorial"
        # Editorial caps at 8 → [8, 4] = 2 segments (vs Default's 3).
        assert len(body["segments"]) == 2
        # Persisted: reload reflects the new style.
        assert client.get(f"/projects/{pid}/captions").json()["style"] == "editorial"

    def test_invalid_style_returns_400(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4)
        r = client.put(f"/projects/{pid}/captions/style", json={"style": "neon"})
        assert r.status_code == 400


class TestBurnInToggle:
    def test_toggle_persists(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4)
        r = client.put(f"/projects/{pid}/captions/burn-in", json={"burn_in": False})
        assert r.status_code == 200 and r.json()["burn_in"] is False
        assert client.get(f"/projects/{pid}/captions").json()["burn_in"] is False

    def test_missing_field_422(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4)
        assert client.put(f"/projects/{pid}/captions/burn-in", json={}).status_code == 422


class TestEditsAndRegeneration:
    def test_edit_persists_and_survives_regeneration(self, client: TestClient, sample_mp4: Path) -> None:
        pid = _seed_project_with_transcript(client, sample_mp4, n_words=12)
        captions = client.get(f"/projects/{pid}/captions").json()
        # Edit the first segment's text.
        captions["segments"][0]["edited_text"] = "MY EDIT"
        assert client.put(f"/projects/{pid}/captions", json=captions).json()["status"] == "saved"

        # GET reflects the edit (edited_text persisted).
        reloaded = client.get(f"/projects/{pid}/captions").json()
        assert reloaded["segments"][0]["edited_text"] == "MY EDIT"

        # Regenerate (same style/transcript → same word_ids) preserves it.
        regen = client.post(f"/projects/{pid}/captions/regenerate").json()
        assert regen["segments"][0]["edited_text"] == "MY EDIT"

    def test_regenerate_without_transcript_400(self, client: TestClient, sample_mp4: Path) -> None:
        pid = client.post("/projects", json={"video_path": str(sample_mp4)}).json()["project_id"]
        assert client.post(f"/projects/{pid}/captions/regenerate").status_code == 400

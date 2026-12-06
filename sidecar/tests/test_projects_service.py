"""Pure-logic tests for `sidecar.app.services.projects`.

Covers:
- `_sanitize_for_filename` (escapes filesystem-hostile chars)
- `default_projects_root` / `app_support_dir` / `recent_index_path`
  (platform-correct locations under the test's tmp $HOME)
- `create_project` (directory layout, manifest contents, edits.json
  scaffold, thumbnails/, recent-index update)
- `load_project` (lookup, missing-on-disk pruning, last_opened_at bump)
- `read_edits` / `write_edits` (atomic rename, default shape, key
  backfill, JSON parse-error fallback)
- `list_recent_projects` (most-recent-first ordering, missing-on-disk
  pruning)
- `project_to_response` (transcript+edits inlining)

Every test runs under the `tmp_home` fixture so the user's real
`~/TextBased/Projects` and app-support dir never get touched.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from sidecar.app.services import projects as P
from sidecar.app.services.projects import (
    DEFAULT_AUDIO_PAYLOAD,
    DEFAULT_CAPTIONS_PAYLOAD,
    DEFAULT_EDITS,
    DEFAULT_FILLERS_PAYLOAD,
    PROJECT_SUFFIX,
    Project,
    ProjectError,
    RECENT_PROJECTS_CAP,
    _sanitize_for_filename,
    app_support_dir,
    create_project,
    default_projects_root,
    list_recent_projects,
    load_project,
    project_to_response,
    read_audio,
    read_captions,
    read_edits,
    read_fillers,
    recent_index_path,
    write_audio,
    write_captions,
    write_edits,
    write_fillers,
)


# ---------------------------------------------------------------------------
# _sanitize_for_filename
# ---------------------------------------------------------------------------

class TestSanitize:
    def test_passes_alphanumerics_through(self) -> None:
        assert _sanitize_for_filename("MyVideo123") == "MyVideo123"

    def test_collapses_spaces_to_dashes(self) -> None:
        assert _sanitize_for_filename("My Video Final") == "My-Video-Final"

    def test_preserves_dots_and_underscores_and_hyphens(self) -> None:
        # These are filesystem-friendly and useful for version suffixes
        # like `my.video_v2-final`.
        assert _sanitize_for_filename("my.video_v2-final") == "my.video_v2-final"

    def test_replaces_unicode_and_special_chars_with_dashes(self) -> None:
        out = _sanitize_for_filename("café 🎬 video")
        # The exact replacement run-length is implementation detail —
        # what matters is the result is ascii-safe.
        assert all(c.isascii() for c in out)
        assert "/" not in out
        assert "\0" not in out

    def test_strips_leading_and_trailing_separators(self) -> None:
        assert _sanitize_for_filename("---hello---") == "hello"
        assert _sanitize_for_filename("...hello...") == "hello"
        assert _sanitize_for_filename("___hello___") == "hello"

    def test_empty_or_only_specials_becomes_untitled(self) -> None:
        assert _sanitize_for_filename("") == "untitled"
        assert _sanitize_for_filename("...") == "untitled"
        assert _sanitize_for_filename("🎬🎥🎞️") == "untitled"


# ---------------------------------------------------------------------------
# Path locations under tmp_home
# ---------------------------------------------------------------------------

class TestPaths:
    def test_default_projects_root_is_under_home(self, tmp_home: Path) -> None:
        root = default_projects_root()
        assert root == (tmp_home / "TextBased" / "Projects").resolve()

    @pytest.mark.skipif(sys.platform != "darwin", reason="macOS-specific path")
    def test_app_support_dir_on_macos(self, tmp_home: Path) -> None:
        d = app_support_dir()
        assert d == (tmp_home / "Library" / "Application Support" / "TextBased").resolve()

    def test_recent_index_path_is_under_app_support(self, tmp_home: Path) -> None:
        assert recent_index_path().parent == app_support_dir()
        assert recent_index_path().name == "recent.json"


# ---------------------------------------------------------------------------
# create_project
# ---------------------------------------------------------------------------

class TestCreateProject:
    def test_creates_ccproj_directory(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        assert project.path.is_dir()
        assert project.path.name.endswith(PROJECT_SUFFIX)
        assert project.path.parent == default_projects_root()

    def test_writes_manifest_with_expected_fields(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        manifest = json.loads((project.path / "manifest.json").read_text())
        assert manifest["version"] == 1
        assert manifest["project_id"] == project.project_id
        assert manifest["video_path"] == str(sample_mp4)
        assert isinstance(manifest["created_at"], float)
        assert manifest["created_at"] == manifest["updated_at"]

    def test_creates_empty_edits_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        edits = json.loads((project.path / "edits.json").read_text())
        assert edits == {"version": 1, "cuts": []}

    def test_creates_default_fillers_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        """F3 Phase 2a: fillers.json is scaffolded at create time so the
        GET response always has the full shape even before detection
        has run."""
        project = create_project(sample_mp4)
        fillers = json.loads((project.path / "fillers.json").read_text())
        assert fillers == DEFAULT_FILLERS_PAYLOAD

    def test_creates_thumbnails_directory(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        assert (project.path / "thumbnails").is_dir()
        assert list((project.path / "thumbnails").iterdir()) == []

    def test_project_id_is_12_hex_chars(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        import re
        assert re.fullmatch(r"[0-9a-f]{12}", project.project_id)

    def test_dir_name_includes_sanitized_stem_and_id(
        self, tmp_home: Path, sample_mp4: Path,
    ) -> None:
        project = create_project(sample_mp4)
        # stem is "test-1" → sanitized "test-1" → folder "test-1-<id>.ccproj"
        assert project.path.name.startswith("test-1-")
        assert project.path.name.endswith(f"-{project.project_id}{PROJECT_SUFFIX}")

    def test_two_imports_of_same_video_dont_collide(
        self, tmp_home: Path, sample_mp4: Path,
    ) -> None:
        a = create_project(sample_mp4)
        b = create_project(sample_mp4)
        assert a.path != b.path
        assert a.project_id != b.project_id

    def test_creates_recent_entry(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        recent = list_recent_projects()
        assert any(e["project_id"] == project.project_id for e in recent)


# ---------------------------------------------------------------------------
# load_project
# ---------------------------------------------------------------------------

class TestLoadProject:
    def test_loads_existing_project(self, tmp_home: Path, sample_mp4: Path) -> None:
        created = create_project(sample_mp4)
        loaded = load_project(created.project_id)
        assert loaded is not None
        assert loaded.project_id == created.project_id
        assert loaded.path == created.path
        assert loaded.manifest["video_path"] == str(sample_mp4)

    def test_unknown_id_returns_none(self, tmp_home: Path) -> None:
        assert load_project("deadbeefdead") is None

    def test_pruning_when_project_dir_was_deleted(self, tmp_home: Path, sample_mp4: Path) -> None:
        """If a user deletes a .ccproj directory from disk but it's
        still referenced in recent.json, load_project should return
        None and silently prune the stale entry."""
        import shutil
        created = create_project(sample_mp4)
        shutil.rmtree(created.path)

        assert load_project(created.project_id) is None

        # And the recent index no longer references it.
        remaining = list_recent_projects()
        assert all(e["project_id"] != created.project_id for e in remaining)

    def test_load_bumps_last_opened_at(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        original_recent = list_recent_projects()
        original_ts = next(
            e["last_opened_at"]
            for e in original_recent
            if e["project_id"] == project.project_id
        )
        time.sleep(0.02)
        load_project(project.project_id)
        new_recent = list_recent_projects()
        new_ts = next(
            e["last_opened_at"]
            for e in new_recent
            if e["project_id"] == project.project_id
        )
        assert new_ts > original_ts


# ---------------------------------------------------------------------------
# read_edits / write_edits
# ---------------------------------------------------------------------------

class TestEditsReadWrite:
    def _make(self, tmp_home: Path, sample_mp4: Path) -> Project:
        return create_project(sample_mp4)

    def test_read_returns_default_when_file_missing(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.edits_path.unlink()
        assert read_edits(project) == DEFAULT_EDITS

    def test_read_backfills_missing_keys(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        # User wrote only `cuts` — `textOverrides` must be filled in
        # so the client always sees the full shape.
        project.edits_path.write_text(json.dumps({"version": 1, "cuts": []}))
        assert read_edits(project) == {"version": 1, "cuts": [], "textOverrides": {}}

    def test_read_falls_back_on_json_parse_error(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.edits_path.write_text("{not valid json")
        assert read_edits(project) == DEFAULT_EDITS

    def test_read_falls_back_when_top_level_is_array(self, tmp_home: Path, sample_mp4: Path) -> None:
        """The schema is an object; an array means someone wrote
        garbage. Don't crash; serve defaults."""
        project = self._make(tmp_home, sample_mp4)
        project.edits_path.write_text("[1,2,3]")
        assert read_edits(project) == DEFAULT_EDITS

    def test_write_round_trips_payload(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        payload = {
            "version": 1,
            "cuts": [
                {"id": "abc", "startIdx": 5, "endIdx": 7, "reason": "manual", "createdAt": "2026-05-11T00:00:00Z"},
            ],
            "textOverrides": {"42": "edited"},
        }
        write_edits(project, payload)
        assert read_edits(project) == payload

    def test_write_is_atomic_no_tmp_file_left_behind(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        write_edits(project, {"version": 1, "cuts": [], "textOverrides": {}})
        # tmp file was renamed onto the target, not left as a sibling
        siblings = [p for p in project.path.iterdir() if p.name.startswith("edits.json.")]
        assert siblings == []

    def test_write_bumps_manifest_updated_at(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        original = project.manifest["updated_at"]
        time.sleep(0.02)
        write_edits(project, {"version": 1, "cuts": [], "textOverrides": {}})
        new_manifest = json.loads((project.path / "manifest.json").read_text())
        assert new_manifest["updated_at"] > original


# ---------------------------------------------------------------------------
# read_fillers / write_fillers  (F3 Phase 2a-b)
# ---------------------------------------------------------------------------

class TestFillersReadWrite:
    def _make(self, tmp_home: Path, sample_mp4: Path) -> Project:
        return create_project(sample_mp4)

    def test_read_returns_default_when_file_missing(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.fillers_path.unlink()
        assert read_fillers(project) == DEFAULT_FILLERS_PAYLOAD

    def test_read_backfills_missing_keys(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.fillers_path.write_text(json.dumps({"version": 1, "matches": []}))
        result = read_fillers(project)
        assert result == {
            "version": 1, "detected_at": None, "filler_list_used": [], "matches": [],
        }

    def test_read_falls_back_on_corrupt_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.fillers_path.write_text("{not json")
        assert read_fillers(project) == DEFAULT_FILLERS_PAYLOAD

    def test_write_round_trips(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        payload = {
            "version": 1,
            "detected_at": "2026-05-22T00:00:00+00:00",
            "filler_list_used": ["um", "uh"],
            "matches": [
                {"id": "f1", "word_ids": [3], "phrase": "um",
                 "confidence": 0.9, "start_ms": 600, "end_ms": 750, "accepted": None},
            ],
        }
        write_fillers(project, payload)
        assert read_fillers(project) == payload

    def test_write_is_atomic_no_tmp_left_behind(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        write_fillers(project, dict(DEFAULT_FILLERS_PAYLOAD))
        leftovers = [p for p in project.path.iterdir() if p.name.startswith("fillers.json.")]
        assert leftovers == []

    def test_write_bumps_manifest_updated_at(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        original = project.manifest["updated_at"]
        time.sleep(0.02)
        write_fillers(project, dict(DEFAULT_FILLERS_PAYLOAD))
        new_manifest = json.loads((project.path / "manifest.json").read_text())
        assert new_manifest["updated_at"] > original


# ---------------------------------------------------------------------------
# F4 — audio.json (Studio Sound state)
# ---------------------------------------------------------------------------

class TestAudioReadWrite:
    def _make(self, tmp_home: Path, sample_mp4: Path) -> Project:
        return create_project(sample_mp4)

    def test_create_writes_default_audio_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        assert project.audio_path.is_file()
        assert read_audio(project) == DEFAULT_AUDIO_PAYLOAD
        # Studio Sound is off by default — export uses original audio (F4.7).
        assert read_audio(project)["studio_sound_enabled"] is False
        assert read_audio(project)["enhanced_at"] is None

    def test_read_returns_default_when_file_missing(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.audio_path.unlink()
        assert read_audio(project) == DEFAULT_AUDIO_PAYLOAD

    def test_read_backfills_missing_keys(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.audio_path.write_text(json.dumps({"studio_sound_enabled": True}))
        result = read_audio(project)
        assert result["studio_sound_enabled"] is True
        # Everything else backfilled from the default shape.
        assert result["enhanced_at"] is None
        assert result["filter_used"] is None
        assert set(result.keys()) == set(DEFAULT_AUDIO_PAYLOAD.keys())

    def test_read_falls_back_on_corrupt_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.audio_path.write_text("{not json")
        assert read_audio(project) == DEFAULT_AUDIO_PAYLOAD

    def test_write_round_trips(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        payload = {
            "version": 1,
            "studio_sound_enabled": True,
            "enhanced_at": "2026-06-22T00:00:00+00:00",
            "filter_used": "afftdn=nr=12:nf=-25",
            "source_duration_seconds": 166.069,
            "output_duration_seconds": 166.069,
        }
        write_audio(project, payload)
        assert read_audio(project) == payload

    def test_write_is_atomic_no_tmp_left_behind(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        write_audio(project, dict(DEFAULT_AUDIO_PAYLOAD))
        leftovers = [p for p in project.path.iterdir() if p.name.startswith("audio.json.")]
        assert leftovers == []

    def test_write_bumps_manifest_updated_at(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        original = project.manifest["updated_at"]
        time.sleep(0.02)
        write_audio(project, dict(DEFAULT_AUDIO_PAYLOAD))
        new_manifest = json.loads((project.path / "manifest.json").read_text())
        assert new_manifest["updated_at"] > original


# ---------------------------------------------------------------------------
# F5 — captions.json (caption state)
# ---------------------------------------------------------------------------

class TestCaptionsReadWrite:
    def _make(self, tmp_home: Path, sample_mp4: Path) -> Project:
        return create_project(sample_mp4)

    def test_create_writes_default_captions_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        assert project.captions_path.is_file()
        c = read_captions(project)
        assert c == DEFAULT_CAPTIONS_PAYLOAD
        assert c["style"] == "default" and c["burn_in"] is True and c["segments"] == []

    def test_read_returns_default_when_missing(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.captions_path.unlink()
        assert read_captions(project) == DEFAULT_CAPTIONS_PAYLOAD

    def test_read_backfills_and_repairs_segments(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.captions_path.write_text(json.dumps({"style": "code"}))  # no segments key
        c = read_captions(project)
        assert c["style"] == "code"
        assert c["burn_in"] is True       # backfilled
        assert c["segments"] == []        # repaired to a list

    def test_read_falls_back_on_corrupt_json(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        project.captions_path.write_text("{not json")
        assert read_captions(project) == DEFAULT_CAPTIONS_PAYLOAD

    def test_write_round_trips(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        payload = {
            "version": 1, "style": "editorial", "burn_in": False,
            "segments": [{"id": "cap-0-2", "start_ms": 0, "end_ms": 500,
                          "text": "hi there friend", "word_ids": [0, 1, 2],
                          "edited_text": "custom", "highlight_word_id": None}],
        }
        write_captions(project, payload)
        assert read_captions(project) == payload

    def test_write_is_atomic_no_tmp_left_behind(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = self._make(tmp_home, sample_mp4)
        write_captions(project, dict(DEFAULT_CAPTIONS_PAYLOAD))
        leftovers = [p for p in project.path.iterdir() if p.name.startswith("captions.json.")]
        assert leftovers == []


# ---------------------------------------------------------------------------
# list_recent_projects
# ---------------------------------------------------------------------------

class TestRecentList:
    def test_empty_when_index_missing(self, tmp_home: Path) -> None:
        assert list_recent_projects() == []

    def test_lists_in_most_recent_first_order(self, tmp_home: Path, sample_mp4: Path) -> None:
        a = create_project(sample_mp4)
        time.sleep(0.01)
        b = create_project(sample_mp4)
        time.sleep(0.01)
        c = create_project(sample_mp4)
        recent = list_recent_projects()
        # Newest first.
        assert [e["project_id"] for e in recent[:3]] == [c.project_id, b.project_id, a.project_id]

    def test_caps_at_RECENT_PROJECTS_CAP(self, tmp_home: Path, sample_mp4: Path) -> None:
        """Beyond the cap, the oldest entry drops off."""
        for _ in range(RECENT_PROJECTS_CAP + 5):
            create_project(sample_mp4)
        assert len(list_recent_projects()) == RECENT_PROJECTS_CAP

    def test_prunes_entries_for_deleted_projects(self, tmp_home: Path, sample_mp4: Path) -> None:
        import shutil
        a = create_project(sample_mp4)
        b = create_project(sample_mp4)
        shutil.rmtree(a.path)
        remaining = list_recent_projects()
        assert [e["project_id"] for e in remaining] == [b.project_id]


# ---------------------------------------------------------------------------
# project_to_response
# ---------------------------------------------------------------------------

class TestProjectToResponse:
    def test_includes_full_shape(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        body = project_to_response(project)
        assert set(body.keys()) == {
            "project_id", "path", "video_path", "language",
            "created_at", "updated_at",
            "transcript", "edits", "fillers", "audio", "captions",
        }

    def test_transcript_is_null_when_not_transcribed(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        body = project_to_response(project)
        assert body["transcript"] is None

    def test_transcript_is_inlined_when_present(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        payload = {"language": "en", "duration_seconds": 1.5, "words": [{"text": "hi"}]}
        project.transcript_path.write_text(json.dumps(payload))
        body = project_to_response(project)
        assert body["transcript"] == payload

    def test_edits_always_present_with_full_shape(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        body = project_to_response(project)
        assert body["edits"] == {"version": 1, "cuts": [], "textOverrides": {}}

    def test_edits_reflect_what_was_written(self, tmp_home: Path, sample_mp4: Path) -> None:
        project = create_project(sample_mp4)
        write_edits(project, {
            "version": 1,
            "cuts": [{"id": "x", "startIdx": 0, "endIdx": 1, "reason": "manual", "createdAt": "t"}],
            "textOverrides": {},
        })
        body = project_to_response(project)
        assert body["edits"]["cuts"][0]["id"] == "x"


# ---------------------------------------------------------------------------
# ADR 0013 — legacy data-dir migration (CleanCut → TextBased)
# ---------------------------------------------------------------------------

def _seed_legacy_install(tmp_home: Path) -> tuple[Path, Path]:
    """A pre-rename install: one project under ~/CleanCut/Projects and a
    recent.json in the old app-support dir pointing at it."""
    legacy_root = tmp_home / P.LEGACY_APP_DIR_NAME
    proj = legacy_root / "Projects" / "clip-abc123def456.ccproj"
    proj.mkdir(parents=True)
    (proj / P.MANIFEST_FILENAME).write_text(json.dumps({"project_id": "abc123def456"}))
    legacy_support = P._app_support_dir_for(P.LEGACY_APP_DIR_NAME)
    legacy_support.mkdir(parents=True)
    (legacy_support / "recent.json").write_text(json.dumps([
        {"project_id": "abc123def456", "path": str(proj.resolve()),
         "video_name": "clip.mp4", "last_opened_at": 1.0},
    ]))
    return legacy_root, legacy_support


class TestLegacyMigration:
    def test_moves_dirs_and_rewrites_recent_paths(self, tmp_home: Path) -> None:
        legacy_root, legacy_support = _seed_legacy_install(tmp_home)

        assert P.migrate_legacy_dirs() is True

        assert not legacy_root.exists()
        assert not legacy_support.exists()
        moved = P.default_projects_root() / "clip-abc123def456.ccproj"
        assert (moved / P.MANIFEST_FILENAME).is_file()
        entries = json.loads(P.recent_index_path().read_text())
        assert entries[0]["path"] == str(moved)
        # The rewritten entry is live — the recent list does not prune it.
        assert [e["project_id"] for e in P.list_recent_projects()] == ["abc123def456"]

    def test_noop_when_new_dirs_already_exist(self, tmp_home: Path) -> None:
        legacy_root, legacy_support = _seed_legacy_install(tmp_home)
        P.default_projects_root().mkdir(parents=True)
        P.app_support_dir().mkdir(parents=True)

        assert P.migrate_legacy_dirs() is False
        assert legacy_root.is_dir()      # never merged, never deleted
        assert legacy_support.is_dir()

    def test_noop_on_fresh_install(self, tmp_home: Path) -> None:
        assert P.migrate_legacy_dirs() is False
        assert not (tmp_home / P.APP_DIR_NAME).exists()

    def test_idempotent(self, tmp_home: Path) -> None:
        _seed_legacy_install(tmp_home)
        assert P.migrate_legacy_dirs() is True
        assert P.migrate_legacy_dirs() is False

"""Tests for `sidecar.app.services.settings`.

The settings file is small and hand-edited; the loader's job is to
return a usable dict even when the file is missing, corrupt, or has
unexpected shape.
"""
from __future__ import annotations

import json
from pathlib import Path

from sidecar.app.services.filler_detect import (
    DEFAULT_FILLERS,
    DEFAULT_HINGLISH_FILLERS,
)
from sidecar.app.services.settings import (
    SETTINGS_FILENAME,
    default_settings,
    get_active_filler_list,
    read_settings,
    settings_path,
)


class TestSettingsPath:
    def test_under_app_support_dir(self, tmp_home: Path) -> None:
        # On macOS, settings.json sits next to recent.json.
        assert settings_path().parent.name == "TextBased"
        assert settings_path().name == SETTINGS_FILENAME


class TestReadSettings:
    def test_returns_defaults_when_file_missing(self, tmp_home: Path) -> None:
        assert read_settings() == default_settings()

    def test_returns_defaults_on_corrupt_json(self, tmp_home: Path) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not valid json")
        assert read_settings() == default_settings()

    def test_returns_defaults_when_top_level_is_array(self, tmp_home: Path) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[]")
        assert read_settings() == default_settings()

    def test_user_overrides_english_filler_list(self, tmp_home: Path) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "version": 1,
            "fillers": {"english": ["um", "uh"], "hindi": []},
        }))
        s = read_settings()
        assert s["fillers"]["english"] == ["um", "uh"]

    def test_backfills_missing_fillers_key(self, tmp_home: Path) -> None:
        """If the user wrote a partial settings file, missing keys get
        the default fallback so callers always see the full shape."""
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1}))
        s = read_settings()
        assert "fillers" in s
        assert "english" in s["fillers"]


class TestGetActiveFillerList:
    # v1.1 A2 contract change: the active list is ALWAYS english+hinglish
    # (code-switched fillers appear in en transcripts too); 'hi' adds the
    # Devanagari list. See test_hindi_fillers.py for the language switch.

    def test_falls_back_to_defaults_when_no_settings(self, tmp_home: Path) -> None:
        assert sorted(get_active_filler_list()) == sorted(
            DEFAULT_FILLERS + DEFAULT_HINGLISH_FILLERS
        )

    def test_returns_user_overridden_list(self, tmp_home: Path) -> None:
        custom = ["um", "uh", "you know"]
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "version": 1,
            "fillers": {"english": custom, "hindi": []},
        }))
        # No hinglish key in the user's file → shipped hinglish defaults join.
        assert get_active_filler_list() == custom + DEFAULT_HINGLISH_FILLERS

    def test_falls_back_when_english_is_not_a_list(self, tmp_home: Path) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "version": 1,
            "fillers": {"english": "nope", "hindi": []},
        }))
        assert sorted(get_active_filler_list()) == sorted(
            DEFAULT_FILLERS + DEFAULT_HINGLISH_FILLERS
        )

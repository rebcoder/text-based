"""F3 Phase 2e — user-editable settings.json.

Single-user app, so we keep this tiny: read the file if it exists,
return defaults otherwise. No write API in v1 — the file is hand-
editable per the F3 prompt; a settings UI is post-launch.

Shape:
    {
      "version": 1,
      "fillers": {
        "english": ["um", "uh", ...],
        "hindi": []
      }
    }

The Hindi field stays empty in v1.0 (PRD §F3.9 defers Hindi to v1.1).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sidecar.app.services.filler_detect import (
    DEFAULT_FILLERS,
    DEFAULT_HINDI_FILLERS,
    DEFAULT_HINGLISH_FILLERS,
)
from sidecar.app.services.projects import app_support_dir

logger = logging.getLogger("textbased.settings")

SETTINGS_FILENAME = "settings.json"
SETTINGS_VERSION = 1


def settings_path() -> Path:
    """Resolved at call time so test fixtures that override $HOME work."""
    return app_support_dir() / SETTINGS_FILENAME


def default_settings() -> dict[str, Any]:
    return {
        "version": SETTINGS_VERSION,
        "fillers": {
            "english": list(DEFAULT_FILLERS),
            # v1.1 A2: populated (was an empty v1.0 placeholder). `hindi`
            # is Devanagari for hi-mode transcripts; `hinglish` is the
            # romanized code-switch list, active in EVERY language mode.
            "hindi": list(DEFAULT_HINDI_FILLERS),
            "hinglish": list(DEFAULT_HINGLISH_FILLERS),
        },
    }


def read_settings() -> dict[str, Any]:
    """Load settings.json from the app-support dir. Missing or corrupt
    file → return defaults silently. The CLI doesn't surface settings
    errors to users in v1; the file is hand-edited so bad JSON is the
    user's problem to fix."""
    path = settings_path()
    if not path.is_file():
        return default_settings()
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("settings.json unreadable: %s — using defaults", e)
        return default_settings()
    if not isinstance(data, dict):
        return default_settings()
    # Soft schema: backfill any missing top-level keys so callers don't
    # have to defensive-check every read.
    merged = default_settings()
    merged.update(data)
    if not isinstance(merged.get("fillers"), dict):
        merged["fillers"] = default_settings()["fillers"]
    return merged


def _valid_list(value: Any) -> list[str] | None:
    if isinstance(value, list) and all(isinstance(s, str) for s in value):
        return value
    return None


def get_active_filler_list(
    settings: dict[str, Any] | None = None,
    language: str = "en",
) -> list[str]:
    """The filler list to run detection with (v1.1 A2).

    Always: English + Hinglish — code-switching means romanized Hindi
    fillers ("matlab", "yaar") show up mid-English-sentence, so they're
    checked even when the transcript language is 'en'. When the transcript
    is Hindi, the Devanagari list joins too. Order-preserving dedupe;
    per-key fallback to the shipped defaults when a user's settings.json
    is missing or malforms a key. Note: a settings.json that explicitly
    sets a key to [] disables that group — pre-A2 files carrying the old
    `"hindi": []` placeholder keep Hindi off until the user deletes the
    key or the file.
    """
    if settings is None:
        settings = read_settings()
    fillers = settings.get("fillers") or {}
    english = _valid_list(fillers.get("english"))
    hinglish = _valid_list(fillers.get("hinglish"))
    hindi = _valid_list(fillers.get("hindi"))

    active = list(english if english is not None else DEFAULT_FILLERS)
    active += hinglish if hinglish is not None else DEFAULT_HINGLISH_FILLERS
    if language == "hi":
        active += hindi if hindi is not None else DEFAULT_HINDI_FILLERS

    seen: set[str] = set()
    deduped: list[str] = []
    for f in active:
        key = f.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(f)
    return deduped

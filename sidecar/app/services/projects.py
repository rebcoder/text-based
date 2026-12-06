"""F1 Phase 3 — TextBased project file format and recent-projects index.

A project is a directory ending in `.ccproj` (PRD §6.3 / F1.7). Layout:

    <name>.ccproj/
    ├── manifest.json         # project_id, video_path (absolute), language, timestamps
    ├── transcript.json       # written by transcription
    ├── edits.json            # cuts and text overrides
    ├── fillers.json          # detected verbal tics + accept/reject state
    ├── audio.json            # original vs cleaned audio choice
    ├── enhanced.wav          # cleaned audio, once noise reduction has run
    ├── captions.json         # style, segments, burn-in flag
    ├── chapters.json         # chapter markers
    └── thumbnails/           # poster frame for the recent list

The source video is **referenced**, not copied. Multi-GB copies are slow
and the user might want to keep the project lightweight. PRD §6.3 mentions
an optional "copy mode" — defer to a later milestone if anyone asks.

Recent projects index lives at `~/Library/Application Support/TextBased/recent.json`
on macOS (and the platform-appropriate equivalent elsewhere via
`platformdirs` if we ever add it). Cap at 20 entries, most-recent-first.

These functions are sync because they're all small filesystem ops.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Re-export DEFAULT_EDITS isn't necessary; the symbol is module-public via
# `from sidecar.app.services.projects import DEFAULT_EDITS`.

logger = logging.getLogger("textbased.projects")

# The app was renamed CleanCut → TextBased (ADR 0013). Data dirs follow the
# display name; `migrate_legacy_dirs()` moves a pre-rename install over once.
APP_DIR_NAME = "TextBased"
LEGACY_APP_DIR_NAME = "CleanCut"

MANIFEST_FILENAME = "manifest.json"
TRANSCRIPT_FILENAME = "transcript.json"
EDITS_FILENAME = "edits.json"
FILLERS_FILENAME = "fillers.json"
AUDIO_FILENAME = "audio.json"
ENHANCED_AUDIO_FILENAME = "enhanced.wav"
CAPTIONS_FILENAME = "captions.json"
CHAPTERS_FILENAME = "chapters.json"
THUMBNAILS_DIRNAME = "thumbnails"
PROJECT_SUFFIX = ".ccproj"
MANIFEST_VERSION = 1
RECENT_PROJECTS_CAP = 20


class ProjectError(Exception):
    """User-facing error for project ops. Message is shown to the user."""


# ----------------------------------------------------------------------------
# Default location for new projects
# ----------------------------------------------------------------------------

def default_projects_root() -> Path:
    """Where new .ccproj bundles land by default. Under `~/TextBased/Projects`
    on every platform — lives in the user's home so home-scope passes, and
    isn't confused with the source video's directory."""
    return (Path.home() / APP_DIR_NAME / "Projects").resolve()


def app_support_dir() -> Path:
    """Per-platform app-data directory for recent.json and other small state."""
    return _app_support_dir_for(APP_DIR_NAME)


def _app_support_dir_for(app_dir_name: str) -> Path:
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / app_dir_name).resolve()
    if sys.platform.startswith("win"):
        # %APPDATA% on Windows
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata, app_dir_name).resolve()
    # Linux / fallback: XDG_DATA_HOME or ~/.local/share
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return (base / app_dir_name).resolve()


def recent_index_path() -> Path:
    return app_support_dir() / "recent.json"


# ----------------------------------------------------------------------------
# One-time migration from the pre-rename data dirs (ADR 0013)
# ----------------------------------------------------------------------------

def migrate_legacy_dirs() -> bool:
    """Move a pre-rename install's data over. Called once at sidecar startup.

    `~/CleanCut` → `~/TextBased`, the app-support dir likewise, and then the
    absolute `.ccproj` paths inside recent.json are rewritten so the recent
    list survives the move. Rules:

    - A dir is moved only when the new one does not exist yet. Never merges,
      never deletes, so an already-migrated machine and a fresh install are
      both no-ops.
    - Any failure is logged and swallowed — a migration hiccup must never
      stop the app from starting; the worst case is the old behaviour (an
      empty recent list, projects still on disk).

    Returns True if anything was moved or rewritten.
    """
    home = Path.home()
    changed = False
    try:
        changed |= _move_legacy_dir(home / LEGACY_APP_DIR_NAME, home / APP_DIR_NAME)
        changed |= _move_legacy_dir(
            _app_support_dir_for(LEGACY_APP_DIR_NAME), app_support_dir()
        )
        changed |= _rewrite_recent_paths(
            old_root=(home / LEGACY_APP_DIR_NAME).resolve(),
            new_root=(home / APP_DIR_NAME).resolve(),
        )
    except Exception as e:  # noqa: BLE001 — never block startup
        logger.warning("legacy data-dir migration skipped: %s", e)
    return changed


def _move_legacy_dir(old: Path, new: Path) -> bool:
    if new.exists() or not old.is_dir():
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    old.rename(new)
    logger.info("migrated %s -> %s", old, new)
    return True


def _rewrite_recent_paths(old_root: Path, new_root: Path) -> bool:
    """Point recent.json entries at the moved location. Only entries whose
    old path is gone AND whose new path holds a manifest are touched."""
    entries = _read_recent()
    if not entries:
        return False
    old_prefix = str(old_root) + os.sep
    rewritten = 0
    for entry in entries:
        p = str(entry.get("path", ""))
        if not p.startswith(old_prefix):
            continue
        candidate = new_root / p[len(old_prefix):]
        if not Path(p).exists() and (candidate / MANIFEST_FILENAME).is_file():
            entry["path"] = str(candidate)
            rewritten += 1
    if rewritten:
        _write_recent(entries)
        logger.info("rewrote %d recent-project path(s) after rename", rewritten)
    return rewritten > 0


# ----------------------------------------------------------------------------
# Project lifecycle
# ----------------------------------------------------------------------------

@dataclass
class Project:
    project_id: str
    path: Path
    manifest: dict[str, Any]

    @property
    def transcript_path(self) -> Path:
        return self.path / TRANSCRIPT_FILENAME

    @property
    def edits_path(self) -> Path:
        return self.path / EDITS_FILENAME

    @property
    def fillers_path(self) -> Path:
        return self.path / FILLERS_FILENAME

    @property
    def audio_path(self) -> Path:
        return self.path / AUDIO_FILENAME

    @property
    def enhanced_audio_path(self) -> Path:
        return self.path / ENHANCED_AUDIO_FILENAME

    @property
    def captions_path(self) -> Path:
        return self.path / CAPTIONS_FILENAME

    @property
    def chapters_path(self) -> Path:
        return self.path / CHAPTERS_FILENAME

    @property
    def video_path(self) -> Path:
        return Path(self.manifest["video_path"])


def _sanitize_for_filename(name: str) -> str:
    """Strip filesystem-hostile characters from a video filename so we can
    use it inside a .ccproj directory name."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")
    return cleaned or "untitled"


def create_project(
    video_path: Path,
    projects_root: Path | None = None,
    language: str = "auto",
) -> Project:
    """Create a new .ccproj directory referencing the given video file.

    `video_path` must already be validated (existence + home-scope + format)
    by the caller — this function does not re-check. `language` is the user's
    transcription-language preference (v1.1 A1: 'auto' | 'en' | 'hi'), stored
    in the manifest; the resolved language of an actual transcription lives
    in transcript.json — changing the preference never retroactively
    retranscribes.
    """
    root = (projects_root or default_projects_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)

    project_id = secrets.token_hex(6)
    stem = _sanitize_for_filename(video_path.stem)
    # Suffix with project_id so re-importing the same video doesn't collide.
    proj_dir = (root / f"{stem}-{project_id}{PROJECT_SUFFIX}").resolve()
    try:
        proj_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as e:
        # Astronomically unlikely with 48 bits of entropy, but bail clean.
        raise ProjectError(
            f"Project directory already exists: {proj_dir}. "
            "Try importing again."
        ) from e

    (proj_dir / THUMBNAILS_DIRNAME).mkdir()

    now = time.time()
    manifest = {
        "version": MANIFEST_VERSION,
        "project_id": project_id,
        "video_path": str(video_path),
        "language": language,
        "created_at": now,
        "updated_at": now,
    }
    _write_json(proj_dir / MANIFEST_FILENAME, manifest)
    # edits.json starts empty so F2 can append without checking existence.
    _write_json(proj_dir / EDITS_FILENAME, {"version": 1, "cuts": []})
    # fillers.json starts as a "not yet detected" payload so F3 readers
    # don't have to special-case absence. detect_and_persist_fillers
    # (called from the transcribe worker) replaces this with real
    # detection output once transcription completes.
    _write_json(proj_dir / FILLERS_FILENAME, dict(DEFAULT_FILLERS_PAYLOAD))
    # audio.json starts with Studio Sound off and no enhanced.wav yet
    # (enhanced_at=None). The F4 enhance job writes the real payload; the
    # toggle route flips studio_sound_enabled. See ADR 0009.
    _write_json(proj_dir / AUDIO_FILENAME, dict(DEFAULT_AUDIO_PAYLOAD))
    # captions.json (F5) starts empty — segments are derived from the
    # transcript, so there's nothing to generate until F1 has run. The
    # GET /captions route generates on first read once a transcript exists.
    _write_json(proj_dir / CAPTIONS_FILENAME, dict(DEFAULT_CAPTIONS_PAYLOAD))

    project = Project(project_id=project_id, path=proj_dir, manifest=manifest)
    _touch_recent(project)
    logger.info("created project %s at %s", project_id, proj_dir)
    return project


def load_project(project_id: str, *, touch: bool = True) -> Project | None:
    """Find an existing project by id via the recent index.

    `touch=False` skips the last_opened_at bump — for reads that are not
    the user opening the project (thumbnail requests from the recent list
    would otherwise reorder that very list).

    Returns None if not found. We deliberately do NOT scan the whole disk —
    only projects the user has touched recently are addressable by id. If
    the recent index is lost, the project is still on disk and can be
    re-imported (by POST /projects with the same video, which will create
    a new project_id and re-transcribe).
    """
    entries = _read_recent()
    for entry in entries:
        if entry.get("project_id") == project_id:
            proj_dir = Path(entry["path"])
            if not (proj_dir / MANIFEST_FILENAME).is_file():
                # Recent index points to a project that's been deleted on disk.
                # Prune the entry, return None.
                _remove_from_recent(project_id)
                return None
            manifest = _read_json(proj_dir / MANIFEST_FILENAME)
            project = Project(project_id=project_id, path=proj_dir, manifest=manifest)
            if touch:
                _touch_recent(project)  # bump last_opened_at
            return project
    return None


def project_to_response(project: Project, *, include_transcript: bool = True) -> dict[str, Any]:
    """Serialize a project for the GET /projects/{id} response.

    The `edits` field carries the user's cut list + text overrides from
    F2 Phase 4. If the project has never been edited, returns a default
    empty-edits payload so the client doesn't have to handle null.
    """
    body: dict[str, Any] = {
        "project_id": project.project_id,
        "path": str(project.path),
        "video_path": project.manifest.get("video_path"),
        # v1.1 A1: transcription-language preference. Pre-A1 manifests lack
        # the key — treat them as auto-detect, which is what they got.
        "language": project.manifest.get("language", "auto"),
        "created_at": project.manifest.get("created_at"),
        "updated_at": project.manifest.get("updated_at"),
    }
    if include_transcript and project.transcript_path.is_file():
        body["transcript"] = _read_json(project.transcript_path)
    else:
        body["transcript"] = None
    body["edits"] = read_edits(project)
    body["fillers"] = read_fillers(project)
    body["audio"] = read_audio(project)
    body["captions"] = read_captions(project)
    return body


DEFAULT_EDITS: dict[str, Any] = {"version": 1, "cuts": [], "textOverrides": {}}

# F3: shape of fillers.json. `detected_at = None` distinguishes "never
# detected" from "detection ran but found nothing"; the latter has a
# real timestamp and an empty `matches` list. The client uses this to
# decide whether to show "No fillers detected" or wait for detection.
DEFAULT_FILLERS_PAYLOAD: dict[str, Any] = {
    "version": 1,
    "detected_at": None,
    "filler_list_used": [],
    "matches": [],
}

# F4: shape of audio.json. `enhanced_at = None` means "no enhanced.wav has
# been produced yet" — distinct from `studio_sound_enabled`, which is the
# user's toggle (F4.7/F4.8) and is independent of whether the artifact
# exists. The toggle can be False while a cached enhanced.wav lingers (user
# turned it off) and True only transiently before the job finishes. The F4
# enhance job fills enhanced_at/filter_used/durations; the toggle route flips
# studio_sound_enabled. See ADR 0009.
DEFAULT_AUDIO_PAYLOAD: dict[str, Any] = {
    "version": 1,
    "studio_sound_enabled": False,
    "enhanced_at": None,
    "filter_used": None,
    "source_duration_seconds": None,
    "output_duration_seconds": None,
}

# F5: shape of captions.json. `segments` is empty until generated from the
# transcript (the GET /captions route does this on first read). `style` and
# `burn_in` are the only authored top-level state; per-segment `edited_text`
# overrides live inside each segment. burn_in defaults True (PRD §F5.7 —
# burn-in is the default; turning it off exports an .srt sidecar instead).
DEFAULT_CAPTIONS_PAYLOAD: dict[str, Any] = {
    "version": 1,
    "style": "default",
    "burn_in": True,
    "segments": [],
}

# v1.1 A3: shape of chapters.json. `chapters` are derived (regenerated on
# every GET, since they depend on the cut set); per-chapter `edited_title`
# is the only authored state, keyed by the chapter's deterministic id.
DEFAULT_CHAPTERS_PAYLOAD: dict[str, Any] = {
    "version": 1,
    "generated_at": None,
    "chapters": [],
}


def read_edits(project: Project) -> dict[str, Any]:
    """Load edits.json, falling back to the default shape if missing/empty.
    The default empty file is created at `create_project` time but a fresh
    project might still race with this call — be defensive."""
    if not project.edits_path.is_file():
        return dict(DEFAULT_EDITS)
    try:
        data = _read_json(project.edits_path)
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_EDITS)
    # Backfill any missing keys so the client always sees the full shape.
    return {**DEFAULT_EDITS, **(data if isinstance(data, dict) else {})}


def write_edits(project: Project, edits: dict[str, Any]) -> None:
    """Atomic-ish write of edits.json. We write to a sibling temp file and
    rename, so a power loss during F2's auto-save can't leave a half-
    written cut list."""
    _atomic_write_json(project.edits_path, edits)
    _touch_manifest(project)


def read_fillers(project: Project) -> dict[str, Any]:
    """Same defensive pattern as `read_edits`. Returns the
    DEFAULT_FILLERS_PAYLOAD shape (with `detected_at=None`) when the
    file is missing or unreadable. Backfills missing keys so the
    client always sees the full schema."""
    if not project.fillers_path.is_file():
        return dict(DEFAULT_FILLERS_PAYLOAD)
    try:
        data = _read_json(project.fillers_path)
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_FILLERS_PAYLOAD)
    if not isinstance(data, dict):
        return dict(DEFAULT_FILLERS_PAYLOAD)
    return {**DEFAULT_FILLERS_PAYLOAD, **data}


def write_fillers(project: Project, fillers: dict[str, Any]) -> None:
    """Atomic write of fillers.json. Used by the F3 detection worker
    (write fresh detection results) and by the PUT /fillers route (user
    accepted/rejected matches in the modal)."""
    _atomic_write_json(project.fillers_path, fillers)
    _touch_manifest(project)


def read_audio(project: Project) -> dict[str, Any]:
    """Load audio.json (F4 Studio Sound state). Same defensive pattern as
    `read_fillers`: returns DEFAULT_AUDIO_PAYLOAD when the file is missing or
    unreadable, and backfills missing keys so the client always sees the full
    schema."""
    if not project.audio_path.is_file():
        return dict(DEFAULT_AUDIO_PAYLOAD)
    try:
        data = _read_json(project.audio_path)
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_AUDIO_PAYLOAD)
    if not isinstance(data, dict):
        return dict(DEFAULT_AUDIO_PAYLOAD)
    return {**DEFAULT_AUDIO_PAYLOAD, **data}


def write_audio(project: Project, audio: dict[str, Any]) -> None:
    """Atomic write of audio.json. Used by the F4 enhance job (record the
    fresh enhanced.wav) and the PUT /audio toggle route (flip
    studio_sound_enabled)."""
    _atomic_write_json(project.audio_path, audio)
    _touch_manifest(project)


def read_captions(project: Project) -> dict[str, Any]:
    """Load captions.json (F5). Same defensive pattern as `read_fillers`:
    returns DEFAULT_CAPTIONS_PAYLOAD when missing/unreadable and backfills
    missing top-level keys so the client always sees the full shape."""
    if not project.captions_path.is_file():
        return dict(DEFAULT_CAPTIONS_PAYLOAD)
    try:
        data = _read_json(project.captions_path)
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_CAPTIONS_PAYLOAD)
    if not isinstance(data, dict):
        return dict(DEFAULT_CAPTIONS_PAYLOAD)
    merged = {**DEFAULT_CAPTIONS_PAYLOAD, **data}
    if not isinstance(merged.get("segments"), list):
        merged["segments"] = []
    return merged


def write_captions(project: Project, captions: dict[str, Any]) -> None:
    """Atomic write of captions.json. Used by the F5 routes (regenerate on
    style/transcript change, save per-segment edits, toggle burn-in)."""
    _atomic_write_json(project.captions_path, captions)
    _touch_manifest(project)


def set_project_language(project: Project, language: str) -> None:
    """Persist the transcription-language preference (v1.1 A1) into the
    manifest. Only the preference changes — an existing transcript is left
    untouched (no retroactive retranscription)."""
    project.manifest["language"] = language
    project.manifest["updated_at"] = time.time()
    _write_json(project.path / MANIFEST_FILENAME, project.manifest)


def read_chapters(project: Project) -> dict[str, Any]:
    """Load chapters.json (v1.1 A3). Same defensive pattern as
    `read_captions`."""
    if not project.chapters_path.is_file():
        return dict(DEFAULT_CHAPTERS_PAYLOAD)
    try:
        data = _read_json(project.chapters_path)
    except (json.JSONDecodeError, OSError):
        return dict(DEFAULT_CHAPTERS_PAYLOAD)
    if not isinstance(data, dict):
        return dict(DEFAULT_CHAPTERS_PAYLOAD)
    merged = {**DEFAULT_CHAPTERS_PAYLOAD, **data}
    if not isinstance(merged.get("chapters"), list):
        merged["chapters"] = []
    return merged


def write_chapters(project: Project, chapters: dict[str, Any]) -> None:
    """Atomic write of chapters.json (v1.1 A3 routes)."""
    _atomic_write_json(project.chapters_path, chapters)
    _touch_manifest(project)


def _atomic_write_json(target: Path, payload: Any) -> None:
    """Write JSON via tmp + rename so a crash mid-write doesn't leave a
    truncated file. Shared between edits.json and fillers.json."""
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.replace(target)


def _touch_manifest(project: Project) -> None:
    """Bump the project's updated_at so the recent list reflects activity."""
    project.manifest["updated_at"] = time.time()
    _write_json(project.path / MANIFEST_FILENAME, project.manifest)


# ----------------------------------------------------------------------------
# Recent projects index
# ----------------------------------------------------------------------------

def list_recent_projects() -> list[dict[str, Any]]:
    """Read recent.json, prune entries whose .ccproj is missing on disk,
    return the surviving list (most-recent-first)."""
    entries = _read_recent()
    alive: list[dict[str, Any]] = []
    pruned = False
    for entry in entries:
        if (Path(entry["path"]) / MANIFEST_FILENAME).is_file():
            alive.append(entry)
        else:
            pruned = True
    if pruned:
        _write_recent(alive)
    return alive


def _touch_recent(project: Project) -> None:
    """Insert or update the project at position 0; truncate to RECENT_PROJECTS_CAP."""
    entries = _read_recent()
    entries = [e for e in entries if e.get("project_id") != project.project_id]
    entries.insert(0, {
        "project_id": project.project_id,
        "path": str(project.path),
        "video_name": Path(project.manifest.get("video_path", "")).name,
        "last_opened_at": time.time(),
    })
    entries = entries[:RECENT_PROJECTS_CAP]
    _write_recent(entries)


def _remove_from_recent(project_id: str) -> None:
    entries = _read_recent()
    entries = [e for e in entries if e.get("project_id") != project_id]
    _write_recent(entries)


def _read_recent() -> list[dict[str, Any]]:
    path = recent_index_path()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("recent.json corrupt; ignoring: %s", e)
        return []
    if not isinstance(raw, list):
        return []
    return raw


def _write_recent(entries: list[dict[str, Any]]) -> None:
    path = recent_index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, indent=2))


# ----------------------------------------------------------------------------
# Tiny JSON helpers
# ----------------------------------------------------------------------------

def _read_json(path: Path) -> Any:
    return json.loads(path.read_text())


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2))

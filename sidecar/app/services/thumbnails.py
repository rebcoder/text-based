"""Poster frames for the recent-projects list.

One JPEG per project at `<project>.ccproj/thumbnails/poster.jpg`, extracted
with ffmpeg on first request (GET /projects/{id}/thumbnail) rather than at
import time, so projects created before this feature get one too and a
failed extraction never blocks an import. A missing poster is cosmetic: the
UI shows a neutral placeholder.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger("textbased.thumbnails")

POSTER_FILENAME = "poster.jpg"
POSTER_WIDTH = 480          # 2× a 240px card on a Retina display
POSTER_AT_SEC = 1.0         # skip the first frame: often black or a fade-in
_FFMPEG_TIMEOUT_SEC = 20


def poster_path(project_dir: Path) -> Path:
    return project_dir / "thumbnails" / POSTER_FILENAME


def generate_poster(
    video_path: Path,
    out_path: Path,
    *,
    at_sec: float = POSTER_AT_SEC,
    width: int = POSTER_WIDTH,
) -> bool:
    """Extract one frame of `video_path` to `out_path` (JPEG, `width` px wide,
    aspect preserved). Tries `at_sec` first, then 0.0 for clips shorter than
    that. Returns True iff a non-empty file exists afterwards. ffmpeg failures
    are logged, never raised."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for seek in dict.fromkeys((max(0.0, at_sec), 0.0)):   # de-duplicated, ordered
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{seek:.3f}", "-i", str(video_path),
            "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4",
            str(out_path),
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=_FFMPEG_TIMEOUT_SEC, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            logger.warning("poster extraction failed for %s: %s", video_path.name, e)
            return False
        if out_path.is_file() and out_path.stat().st_size > 0:
            return True
        # ffmpeg can leave a 0-byte file when the seek is past the end.
        out_path.unlink(missing_ok=True)
    logger.info("no poster frame extracted for %s", video_path.name)
    return False


def ensure_poster(project_dir: Path, video_path: Path) -> Path | None:
    """Return the poster path, generating it on first call. None when the
    source video is gone or ffmpeg couldn't produce a frame."""
    target = poster_path(project_dir)
    if target.is_file() and target.stat().st_size > 0:
        return target
    if not video_path.is_file():
        return None
    return target if generate_poster(video_path, target) else None

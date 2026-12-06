"""F1 Phase 3 — Project file format routes.

  POST /projects             → create a .ccproj from a video_path
  GET  /projects/{id}        → load project (manifest + transcript inline)
  GET  /projects/recent      → list recently-opened projects (cap 20)

The .ccproj is a directory bundle. Layout and design rationale live in
`sidecar/app/services/projects.py`. POST does NOT start transcription —
the client follows up with a separate POST /jobs/transcribe call.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from sidecar.app.routes.transcribe import _resolve_video_path
from sidecar.app.services.filler_detect import detect_fillers
from sidecar.app.services.projects import (
    ProjectError,
    create_project,
    list_recent_projects,
    load_project,
    project_to_response,
    read_audio,
    read_fillers,
    write_audio,
    write_edits,
    write_fillers,
)
from sidecar.app.services.settings import get_active_filler_list, read_settings
from sidecar.app.services.thumbnails import ensure_poster

logger = logging.getLogger("textbased.routes.projects")

router = APIRouter(prefix="/projects", tags=["projects"])


class CreateProjectRequest(BaseModel):
    video_path: str = Field(..., description="Absolute path to MP4/MOV file.")
    language: Literal["auto", "en", "hi"] = Field(
        "auto",
        description="Transcription-language preference (v1.1 A1). Stored in "
        "the manifest; applied when transcription runs. 'auto' lets Whisper "
        "detect it.",
    )


class UpdateAudioRequest(BaseModel):
    enabled: bool = Field(
        ...,
        description="Whether Studio Sound (noise reduction) is on for this "
        "project. When False, export uses the original audio (F4.7).",
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Create a .ccproj from a video file (does not transcribe).",
)
async def create_project_route(req: CreateProjectRequest) -> dict[str, Any]:
    video_path = _resolve_video_path(req.video_path)
    try:
        project = create_project(video_path, language=req.language)
    except ProjectError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    return project_to_response(project)


@router.get(
    "/recent",
    summary="List recently-opened projects, most-recent first (cap 20).",
)
async def get_recent_projects_route() -> dict[str, Any]:
    # Returned as {"items": [...]} rather than a bare list so we can add
    # fields later (cursor, total) without breaking clients.
    return {"items": list_recent_projects()}


@router.get(
    "/{project_id}",
    summary="Load a project's manifest + transcript + edits.",
)
async def get_project_route(project_id: str) -> dict[str, Any]:
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    return project_to_response(project)


@router.get(
    "/{project_id}/thumbnail",
    summary="Poster frame (JPEG) for the recent-projects list. Generated on first request.",
)
async def get_project_thumbnail_route(project_id: str) -> FileResponse:
    # touch=False: rendering the recent list must not reorder it.
    project = load_project(project_id, touch=False)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    video = Path(str(project.manifest.get("video_path", "")))
    poster = await asyncio.to_thread(ensure_poster, project.path, video)
    if poster is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No poster frame available for this project.",
        )
    return FileResponse(poster, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@router.put(
    "/{project_id}/edits",
    summary="Replace the project's edits.json. F2 Phase 4 auto-save target.",
)
async def update_project_edits_route(project_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Pass-through writer for the edits payload. We don't validate the
    schema here — F2 is the only producer at this point and the client
    knows what it's writing. F3 (filler detection) and later features
    that read this file will own their own validation when they read it.
    """
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    write_edits(project, body)
    return {"status": "saved", "project_id": project_id}


# ---------------------------------------------------------------------------
# F3 — filler routes
# ---------------------------------------------------------------------------

@router.put(
    "/{project_id}/fillers",
    summary="Replace the project's fillers.json. F3 Phase 3d modal target.",
)
async def update_project_fillers_route(project_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Pass-through writer for the F3 fillers payload. The modal hands
    us the full payload with each match's `accepted` flag updated.
    Same atomic-rename writer as edits. Schema isn't validated here —
    F3's frontend is the only producer."""
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    write_fillers(project, body)
    return {"status": "saved", "project_id": project_id}


@router.post(
    "/{project_id}/fillers/detect",
    summary="Re-run filler detection on the existing transcript.",
)
async def redetect_project_fillers_route(project_id: str) -> dict[str, Any]:
    """Phase 2d: trigger a fresh detection pass over the project's
    transcript using the *current* settings.json filler list.

    Replaces fillers.json. Any `accepted` state from the previous
    detection is lost — v1 doesn't merge old decisions with new
    matches. The F3 prompt accepts this; the UI button for this route
    is deferred ("we'll add it later if needed").

    404 if the project doesn't exist; 400 if it hasn't been
    transcribed yet (no transcript.json to scan).
    """
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    if not project.transcript_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Can't detect fillers — this project hasn't been "
                "transcribed yet. Wait for the transcription job to finish."
            ),
        )

    import datetime as dt
    import json
    import secrets

    transcript = json.loads(project.transcript_path.read_text())
    # v1.1 A2: the RESOLVED transcript language (not the manifest preference)
    # picks the filler lists — Devanagari tics only make sense against a
    # Devanagari transcript.
    active_list = get_active_filler_list(
        read_settings(), language=transcript.get("language", "en")
    )
    matches = detect_fillers(transcript, filler_list=active_list)
    payload = {
        "version": 1,
        "detected_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "filler_list_used": list(active_list),
        "matches": [
            {
                "id": secrets.token_hex(6),
                "word_ids": list(m.word_ids),
                "phrase": m.phrase,
                "confidence": m.confidence,
                "start_ms": m.start_ms,
                "end_ms": m.end_ms,
                "accepted": None,
            }
            for m in matches
        ],
    }
    write_fillers(project, payload)
    return payload


# ---------------------------------------------------------------------------
# F4 — Studio Sound toggle (the enhance *job* lives in routes/audio_enhance.py)
# ---------------------------------------------------------------------------

@router.put(
    "/{project_id}/audio",
    summary="Toggle Studio Sound (noise reduction) on/off for a project.",
)
async def update_project_audio_route(
    project_id: str, req: UpdateAudioRequest
) -> dict[str, Any]:
    """Flip `studio_sound_enabled` (F4.7/F4.8) without disturbing the
    job-written fields (enhanced_at, filter_used, durations). Read-modify-
    write so a toggle-off never erases the cached enhanced.wav metadata —
    the user can flip it back on without re-running the job.

    This does NOT run enhancement; the client POSTs /jobs/audio-enhance to
    produce enhanced.wav. Enabling here when no enhanced.wav exists yet is
    allowed (the toggle persists intent); the client decides whether to also
    kick off a job.
    """
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    audio = read_audio(project)
    audio["studio_sound_enabled"] = req.enabled
    write_audio(project, audio)
    return {"status": "saved", "project_id": project_id, "audio": audio}

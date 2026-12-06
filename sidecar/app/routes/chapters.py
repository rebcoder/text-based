"""v1.1 A3 chapter routes — synchronous (generation is sub-millisecond).

  GET /projects/{id}/chapters → detect + return chapters (regenerates on
                                EVERY read, preserving edited titles)
  PUT /projects/{id}/chapters → save per-chapter edited titles

Unlike F5's captions (fill-once on first GET), chapters regenerate on every
GET: they depend on the cut set, which changes constantly during editing,
and the payload is tiny. `edited_title` survives regeneration via the
deterministic `ch-<word index>` ids. The response always carries
`youtube_text` — the ready-to-paste `MM:SS Title` block — so the UI's
"Copy for YouTube description" button never formats timestamps itself
(and pytest can verify the exact YouTube syntax server-side).
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from sidecar.app.services.chapters import (
    format_youtube_chapters,
    generate_chapters,
    now_iso,
)
from sidecar.app.services.projects import (
    Project,
    load_project,
    read_chapters,
    read_edits,
    read_fillers,
    write_chapters,
)

logger = logging.getLogger("textbased.routes.chapters")

router = APIRouter(prefix="/projects", tags=["chapters"])


class ChapterTitleEdit(BaseModel):
    id: str = Field(..., description="Chapter id (ch-<anchor word index>).")
    edited_title: str | None = Field(
        None, description="User's title override; null clears it back to the "
        "suggested title.",
    )


class UpdateChaptersRequest(BaseModel):
    chapters: list[ChapterTitleEdit] = Field(default_factory=list)


def _require_project(project_id: str) -> Project:
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    return project


def _response(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "youtube_text": format_youtube_chapters(payload["chapters"])}


@router.get("/{project_id}/chapters", summary="Detect chapters (regenerates from current cuts).")
async def get_chapters_route(project_id: str) -> dict[str, Any]:
    project = _require_project(project_id)
    if not project.transcript_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Can't detect chapters — this project hasn't been transcribed yet.",
        )
    try:
        transcript = json.loads(project.transcript_path.read_text())
    except (json.JSONDecodeError, OSError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Transcript is unreadable — retranscribe the project.",
        )

    payload = read_chapters(project)
    duration_ms = int(round(float(transcript.get("duration_seconds") or 0.0) * 1000))
    payload["chapters"] = generate_chapters(
        transcript,
        read_edits(project),
        read_fillers(project),
        duration_ms,
        existing=payload["chapters"],
    )
    payload["generated_at"] = now_iso()
    write_chapters(project, payload)
    return _response(payload)


@router.put("/{project_id}/chapters", summary="Save per-chapter title edits.")
async def update_chapters_route(project_id: str, req: UpdateChaptersRequest) -> dict[str, Any]:
    project = _require_project(project_id)
    payload = read_chapters(project)
    edits_by_id = {e.id: e.edited_title for e in req.chapters}
    for ch in payload["chapters"]:
        if ch.get("id") in edits_by_id:
            title = edits_by_id[ch["id"]]
            ch["edited_title"] = title.strip() if isinstance(title, str) and title.strip() else None
    write_chapters(project, payload)
    return _response(payload)

"""F5 caption routes — synchronous (generation is sub-millisecond).

  GET  /projects/{id}/captions            → current segments (auto-generates
                                            on first read once transcribed)
  POST /projects/{id}/captions/regenerate → re-derive from transcript+cuts,
                                            preserving edits (style unchanged)
  PUT  /projects/{id}/captions            → save per-segment edits (pass-through)
  PUT  /projects/{id}/captions/style      → change style + regenerate
  PUT  /projects/{id}/captions/burn-in    → toggle burn-in vs SRT sidecar

Captions are *derived* from the transcript, so unlike edits/fillers they're
regenerated rather than authored. The only authored state is `style`,
`burn_in`, and per-segment `edited_text`. See services/captions.py.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from sidecar.app.models.captions import STYLES, get_style, style_to_dict
from sidecar.app.services.captions import (
    cut_ranges_from_edits,
    regenerate_segments,
)
from sidecar.app.services.projects import (
    DEFAULT_CAPTIONS_PAYLOAD,
    Project,
    load_project,
    read_captions,
    read_edits,
    write_captions,
)

logger = logging.getLogger("textbased.routes.captions")

router = APIRouter(prefix="/projects", tags=["captions"])


class StyleRequest(BaseModel):
    style: str = Field(..., description="One of: default | highlight | editorial | code.")


class BurnInRequest(BaseModel):
    burn_in: bool = Field(
        ...,
        description="True = burn captions into the exported video pixels; "
        "False = export a separate .srt sidecar (F5.7).",
    )


def _require_project(project_id: str) -> Project:
    project = load_project(project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id!r} not found.",
        )
    return project


def _load_inputs(project: Project) -> tuple[dict[str, Any] | None, list]:
    """(transcript or None, cut ranges) — the inputs to generation."""
    transcript: dict[str, Any] | None = None
    if project.transcript_path.is_file():
        try:
            transcript = json.loads(project.transcript_path.read_text())
        except (json.JSONDecodeError, OSError):
            transcript = None
    cuts = cut_ranges_from_edits(read_edits(project))
    return transcript, cuts


def _response(captions: dict[str, Any]) -> dict[str, Any]:
    """Captions payload + the selected style's rendering hints, so the UI can
    drive the overlay's look from the API (the sidecar describes the style;
    the UI maps it to CSS)."""
    return {**captions, "style_meta": style_to_dict(get_style(captions.get("style")))}


@router.get("/{project_id}/captions", summary="Get caption segments (auto-generates on first read).")
async def get_captions_route(project_id: str) -> dict[str, Any]:
    project = _require_project(project_id)
    captions = read_captions(project)
    transcript, cuts = _load_inputs(project)
    # Auto-generate on first read once a transcript exists (F5 acceptance #1:
    # open a transcribed project → captions appear, no user action).
    #
    # This is a deliberate write-on-GET. We generate+persist here rather than
    # at transcription time for two reasons:
    #   1. Back-fill compatibility — projects transcribed before F5 existed
    #      have a transcript but no captions; they get captions on first open
    #      with no migration step.
    #   2. Decoupling from F1 — the transcribe worker doesn't need to know
    #      about captions (it already owns hallucination-filtering + F3 filler
    #      detection; not piling F5 on it too keeps that path focused).
    # After this one-time fill it's a pure read; style/transcript changes go
    # through the explicit regenerate/style routes.
    if transcript and not captions["segments"]:
        style = get_style(captions["style"])
        captions["segments"] = regenerate_segments(transcript, cuts, style, None)
        write_captions(project, captions)
    return _response(captions)


@router.post("/{project_id}/captions/regenerate", summary="Re-derive segments from the transcript (preserves edits).")
async def regenerate_captions_route(project_id: str) -> dict[str, Any]:
    project = _require_project(project_id)
    transcript, cuts = _load_inputs(project)
    if transcript is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Can't generate captions — this project hasn't been "
            "transcribed yet.",
        )
    captions = read_captions(project)
    style = get_style(captions["style"])
    captions["segments"] = regenerate_segments(
        transcript, cuts, style, captions["segments"]
    )
    write_captions(project, captions)
    return _response(captions)


@router.put("/{project_id}/captions", summary="Save per-segment caption edits.")
async def update_captions_route(project_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Pass-through writer for the captions payload (the panel sends the full
    object with `edited_text` set on edited segments). We overlay only the
    known keys onto the stored payload so a malformed body can't drop state."""
    project = _require_project(project_id)
    captions = read_captions(project)
    if isinstance(body.get("segments"), list):
        captions["segments"] = body["segments"]
    if isinstance(body.get("style"), str) and body["style"] in STYLES:
        captions["style"] = body["style"]
    if "burn_in" in body:
        captions["burn_in"] = bool(body["burn_in"])
    write_captions(project, captions)
    return {"status": "saved", "project_id": project_id}


@router.put("/{project_id}/captions/style", summary="Change caption style (regenerates segments).")
async def update_captions_style_route(project_id: str, req: StyleRequest) -> dict[str, Any]:
    if req.style not in STYLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown style {req.style!r}. Valid: {', '.join(STYLES)}.",
        )
    project = _require_project(project_id)
    captions = read_captions(project)
    captions["style"] = req.style
    transcript, cuts = _load_inputs(project)
    if transcript is not None:
        captions["segments"] = regenerate_segments(
            transcript, cuts, get_style(req.style), captions["segments"]
        )
    write_captions(project, captions)
    return _response(captions)


@router.put("/{project_id}/captions/burn-in", summary="Toggle burn-in vs SRT sidecar.")
async def update_captions_burn_in_route(project_id: str, req: BurnInRequest) -> dict[str, Any]:
    project = _require_project(project_id)
    captions = read_captions(project)
    captions["burn_in"] = req.burn_in
    write_captions(project, captions)
    return {"status": "saved", "project_id": project_id, "burn_in": req.burn_in}

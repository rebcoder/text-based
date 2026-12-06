"""F4 Phase 2 HTTP route — job-based audio enhancement.

  POST /jobs/audio-enhance   → create a job, returns {job_id, status:"queued"}

Polling and cancellation reuse the generic job routes already defined in
`routes/transcribe.py` (same /jobs prefix, shared JobRegistry):

  GET    /jobs/{job_id}      → poll job state
  DELETE /jobs/{job_id}      → request cancellation

So this module only adds the POST. The job runs `enhance_audio`, writes
`enhanced.wav` into the project dir, and on success records audio.json
(enhanced_at + filter + durations, studio_sound_enabled=True). Engine and
rationale: ADR 0009.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from sidecar.app.services.audio_enhance import (
    AudioEnhanceCancelled,
    AudioEnhanceRejected,
    _validate_source,
    enhance_audio,
    result_to_dict,
)
from sidecar.app.services.jobs import Job, JobRegistry, JobStatus, get_registry
from sidecar.app.services.projects import (
    Project,
    load_project,
    read_audio,
    write_audio,
)

logger = logging.getLogger("textbased.routes.audio_enhance")

router = APIRouter(prefix="/jobs", tags=["audio-enhance"])


class AudioEnhanceRequest(BaseModel):
    project_id: str = Field(
        ...,
        description="ID of the project (created via POST /projects) whose "
        "audio to enhance. The source video is taken from its manifest.",
    )


# ----------------------------------------------------------------------------
# Background task: runs the enhancement and updates the job + audio.json
# ----------------------------------------------------------------------------

async def _run_enhancement(job: Job, project: Project, video_path: Path) -> None:
    def on_progress(progress: float, message: str) -> None:
        # Same-event-loop mutation, safe (see routes/transcribe.py).
        job.progress = progress
        job.message = message
        job.touch()

    job.status = JobStatus.RUNNING
    job.touch()
    logger.info("job %s started: enhance %s", job.job_id, video_path.name)

    try:
        result = await enhance_audio(
            video_path=video_path,
            output_dir=project.path,
            progress_callback=on_progress,
            cancel_token=job.cancel_token,
        )
        # Persist Studio Sound state. Enabling on success matches F4.1's
        # "toggle on → enhance" flow. Read-modify-write so we don't clobber
        # anything else the client may have written to audio.json.
        audio = read_audio(project)
        audio.update({
            "studio_sound_enabled": True,
            "enhanced_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "filter_used": result.filter_used,
            "source_duration_seconds": result.source_duration_seconds,
            "output_duration_seconds": result.output_duration_seconds,
        })
        write_audio(project, audio)

        job.status = JobStatus.COMPLETED
        job.progress = 1.0
        job.message = "Done"
        job.result = {**result_to_dict(result), "audio": audio}
        logger.info("job %s completed: %s", job.job_id, result.enhanced_path.name)
    except AudioEnhanceCancelled:
        job.status = JobStatus.CANCELLED
        job.message = "Cancelled"
        logger.info("job %s cancelled", job.job_id)
    except AudioEnhanceRejected as e:
        # Rare — pre-validated in the POST handler — but the source could be
        # moved/deleted between validate-and-go.
        job.status = JobStatus.FAILED
        job.error = str(e)
        job.message = "Rejected"
        logger.warning("job %s rejected mid-flight: %s", job.job_id, e)
    except BaseException as e:  # noqa: BLE001 — final boundary for the job
        job.status = JobStatus.FAILED
        job.error = f"{type(e).__name__}: {e}"
        job.message = "Failed"
        logger.exception("job %s failed", job.job_id)
    finally:
        job.touch()


# ----------------------------------------------------------------------------
# Route
# ----------------------------------------------------------------------------

@router.post(
    "/audio-enhance",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create an audio-enhancement job (returns immediately).",
)
async def create_audio_enhance_job(
    req: AudioEnhanceRequest,
    registry: JobRegistry = Depends(get_registry),
) -> dict[str, Any]:
    project = load_project(req.project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {req.project_id!r} not found.",
        )

    # Defense in depth: re-validate the source (existence/format/size/
    # duration) before spawning the job — the file could have moved since
    # project create. Same validation transcription uses.
    try:
        _validate_source(project.video_path)
    except AudioEnhanceRejected as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    job = registry.create()
    job.task = asyncio.create_task(
        _run_enhancement(job, project, project.video_path)
    )
    return {"job_id": job.job_id, "status": job.status.value, "project_id": project.project_id}

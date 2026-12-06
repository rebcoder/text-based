"""F1 Phase 2 HTTP routes — job-based transcription API.

  POST   /jobs/transcribe     → create a job, returns {job_id, status:"queued"}
  GET    /jobs/{job_id}       → poll job state (progress + message + result)
  DELETE /jobs/{job_id}       → request cancellation (idempotent)

Job lifecycle is intentionally long — a 2-hour video transcribe is too long
for a single HTTP request, so the frontend polls GET every 1-2 seconds.
WebSocket / SSE is out of scope for v1.

BREAKING CHANGE in Phase 3 (2026-05-11):
The POST body changed from `{video_path, output_dir}` to `{project_id}`.
The transcribe job now writes into the .ccproj directory the client
already created via POST /projects. video_path and output_dir are derived
from the project's manifest. Old callers that passed video_path /
output_dir directly will get HTTP 422 from Pydantic validation.

Path validation is layered defense:
  1. Tauri's plugin-fs (added in Phase 4) restricts what paths the WebView
     can hand us in the first place — see ADR 0006 for the scope.
  2. This layer re-validates server-side at project-create time. The job
     route trusts the manifest's video_path because POST /projects already
     ran the full validation chain (existence → is_file → home-scope →
     extension → size → duration) before writing the manifest.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from sidecar.app.services.jobs import (
    Job,
    JobRegistry,
    JobStatus,
    TERMINAL_STATUSES,
    get_registry,
)
from sidecar.app.services.projects import load_project, set_project_language
from sidecar.app.services.transcribe import (
    TranscriptionCancelled,
    TranscriptionRejected,
    _validate_input,
    result_to_dict,
    transcribe,
)

logger = logging.getLogger("textbased.routes.transcribe")

router = APIRouter(prefix="/jobs", tags=["transcribe"])


class TranscribeRequest(BaseModel):
    project_id: str = Field(
        ...,
        description="ID of the project (created via POST /projects) to "
        "transcribe into. The video_path is taken from that project's manifest.",
    )
    language: Literal["auto", "en", "hi"] | None = Field(
        None,
        description="v1.1 A1: force the transcription language. Omitted → "
        "the project's manifest preference (default 'auto'). When given, "
        "it's also persisted to the manifest as the new preference.",
    )


# ----------------------------------------------------------------------------
# Path scoping (F1 trip-up #8)
# ----------------------------------------------------------------------------

def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _resolve_within_home(path_str: str, label: str) -> Path:
    """Resolve a client-supplied path and reject anything outside the user's
    home directory. Defense in depth on top of Tauri's plugin-fs scope;
    never trust the WebView just because the connection is on 127.0.0.1."""
    if not path_str:
        raise _bad_request(f"{label} is required.")
    p = Path(path_str).expanduser().resolve()
    home = Path.home().resolve()
    try:
        p.relative_to(home)
    except ValueError:
        raise _bad_request(
            f"{label} must be under your home directory ({home}). Got: {p}"
        )
    return p


def _resolve_video_path(path_str: str) -> Path:
    """Full validation chain for `video_path`, ordered most-specific-first so
    each rejection returns the error the user can actually act on.

    Order: existence → is_file → home-scope → extension → size → duration.

    Existence and is_file run before home-scope because "file not found" is
    a more actionable error than "must be under your home directory" for the
    common case of a typo in the path. Path probing across the home boundary
    is acceptable on a single-user sidecar bound to 127.0.0.1 — no sensitive
    info leaks.
    """
    if not path_str:
        raise _bad_request("video_path is required.")
    p = Path(path_str).expanduser().resolve()

    if not p.exists():
        raise _bad_request(f"File not found: {p}. Check the path and try again.")
    if not p.is_file():
        raise _bad_request(f"video_path is not a file: {p}")

    home = Path.home().resolve()
    try:
        p.relative_to(home)
    except ValueError:
        raise _bad_request(
            f"video_path must be under your home directory ({home}). Got: {p}"
        )

    # Service's _validate_input runs the remaining extension/size/duration
    # checks. is_file is checked there too, but it's idempotent so the
    # redundancy is fine and the messages stay consistent across CLI + HTTP.
    try:
        _validate_input(p)
    except TranscriptionRejected as e:
        raise _bad_request(str(e))

    return p


# ----------------------------------------------------------------------------
# Background task: runs the transcription and updates the job record
# ----------------------------------------------------------------------------

async def _run_transcription(
    job: Job, video_path: Path, output_dir: Path, language: str | None = None
) -> None:
    def on_progress(progress: float, message: str) -> None:
        # Mutating Job here is safe — both the route handlers and this
        # coroutine run on the same asyncio event loop.
        job.progress = progress
        job.message = message
        job.touch()

    job.status = JobStatus.RUNNING
    job.touch()
    logger.info("job %s started: %s (language=%s)", job.job_id, video_path.name, language or "auto")

    try:
        result = await transcribe(
            video_path=video_path,
            output_dir=output_dir,
            progress_callback=on_progress,
            cancel_token=job.cancel_token,
            language=language,
        )
        job.status = JobStatus.COMPLETED
        job.progress = 1.0
        job.message = "Done"
        job.result = result_to_dict(result)
        logger.info(
            "job %s completed: %d words, %d filtered segments",
            job.job_id, result.word_count, result.filtered_segment_count,
        )
    except TranscriptionCancelled:
        job.status = JobStatus.CANCELLED
        job.message = "Cancelled"
        logger.info("job %s cancelled", job.job_id)
    except TranscriptionRejected as e:
        # Should be rare — we pre-validated in the POST handler. Catch
        # anyway because filesystem state can change between validate-and-go.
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
# Routes
# ----------------------------------------------------------------------------

@router.post(
    "/transcribe",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create a transcription job (returns immediately).",
)
async def create_transcribe_job(
    req: TranscribeRequest,
    registry: JobRegistry = Depends(get_registry),
) -> dict[str, Any]:
    project = load_project(req.project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {req.project_id!r} not found.",
        )

    # POST /projects already validated the video_path at create time. Re-run
    # the file-checks (existence + is_file + size) here as defense in depth —
    # the source could have been moved/deleted in the gap between create and
    # transcribe. Skip the home-scope check; the manifest is on disk, we
    # trust what we wrote ourselves.
    video_path = project.video_path
    try:
        _validate_input(video_path)
    except TranscriptionRejected as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    # v1.1 A1: request language wins and becomes the stored preference;
    # otherwise use the manifest's (pre-A1 manifests → 'auto'). WhisperX
    # takes None for auto-detect.
    if req.language is not None and req.language != project.manifest.get("language", "auto"):
        set_project_language(project, req.language)
    preference = req.language or project.manifest.get("language", "auto")
    forced_language = None if preference == "auto" else preference

    job = registry.create()
    job.task = asyncio.create_task(
        _run_transcription(job, video_path, project.path, forced_language)
    )
    return {"job_id": job.job_id, "status": job.status.value, "project_id": project.project_id}


@router.get("/{job_id}", summary="Get current state of a job.")
async def get_job(
    job_id: str,
    registry: JobRegistry = Depends(get_registry),
) -> dict[str, Any]:
    job = registry.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id!r} not found.",
        )
    return job.to_response()


@router.delete("/{job_id}", summary="Request cancellation of a job.")
async def delete_job(
    job_id: str,
    registry: JobRegistry = Depends(get_registry),
) -> dict[str, Any]:
    job = registry.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id!r} not found.",
        )
    if job.status in TERMINAL_STATUSES:
        # Idempotent: cancelling an already-done job is a no-op, not an error.
        return {"job_id": job_id, "status": job.status.value, "message": "already terminal"}
    if job.status == JobStatus.CANCELLING:
        # DELETE called twice on a still-cancelling job — also idempotent.
        return {"job_id": job_id, "status": "cancelling", "message": "already cancelling"}

    # Flip to CANCELLING immediately so concurrent GETs reflect the user's
    # intent. The worker is still alive at this point — it may take up to
    # ~5s to die (SIGTERM grace → SIGKILL per ADR 0007). The _run_transcription
    # background task transitions CANCELLING → CANCELLED when its
    # TranscriptionCancelled handler runs.
    job.status = JobStatus.CANCELLING
    job.message = "Cancelling..."
    job.touch()
    job.cancel_token.set()
    return {"job_id": job_id, "status": "cancelling"}

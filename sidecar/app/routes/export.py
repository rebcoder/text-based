"""F6 Phase 2 HTTP route — job-based export.

  POST /jobs/export   → create a job, returns {job_id, status:"queued"}

Polling and cancellation reuse the generic job routes already defined in
`routes/transcribe.py` (same /jobs prefix, shared JobRegistry):

  GET    /jobs/{job_id}      → poll job state
  DELETE /jobs/{job_id}      → request cancellation

So this module only adds the POST — same shape as routes/audio_enhance.py.

write_srt is NOT a request field: it derives from captions.json's `burn_in`
via services.export.derive_write_srt (the F5 captions panel owns that toggle;
build spec Phase 2: "don't duplicate state").

Concurrency (build spec 4f): one export per project at a time, and at most
MAX_CONCURRENT_EXPORTS sidecar-wide. Violations get 409, as does an existing
file at output_path unless the request carries force=true (the overwrite
confirmation round-trip, spec 3f). The overwrite check races with anything
that creates the file between check and rename — accepted as a risk per
build spec trip-up #8; single-user app, documented, not engineered around.
"""
from __future__ import annotations

import asyncio
import logging
import os
import unicodedata
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from sidecar.app.routes.transcribe import _bad_request
from sidecar.app.services.export import (
    MIN_SOURCE_HEIGHT_FOR_4K,
    AspectRatio,
    ExportCancelled,
    ExportOptions,
    ExportRejected,
    Quality,
    Resolution,
    burn_in_unsupported_reason,
    project_has_captions,
    derive_write_srt,
    export_video,
    probe_source,
    result_to_dict,
)
from sidecar.app.services.jobs import Job, JobRegistry, JobStatus, get_registry
from sidecar.app.services.projects import Project, load_project

logger = logging.getLogger("textbased.routes.export")

router = APIRouter(prefix="/jobs", tags=["export"])

# Build spec 4f: each export is a CPU-hungry ffmpeg encode; beyond two at
# once they just steal cores from each other. Reject, don't queue — the
# UI's flow is one export per open project anyway.
MAX_CONCURRENT_EXPORTS = 2

# job_id → (project_id, resolved output path str) for every export whose
# background task hasn't finished yet. Process-local like the JobRegistry;
# entries are popped in _run_export's `finally`, so a crash of the whole
# sidecar (the only way to leak one) also discards the dict itself.
_active_exports: dict[str, tuple[str, str]] = {}


class ExportRequest(BaseModel):
    project_id: str = Field(
        ...,
        description="ID of the project (created via POST /projects) to "
        "export. Source video, cuts, audio choice, and captions are all "
        "taken from the project's files.",
    )
    output_path: str = Field(
        ...,
        description="Absolute destination for the final video. Must end in "
        ".mp4 and live under the home directory; the parent folder must "
        "already exist.",
    )
    resolution: Resolution = Field(
        "1080p", description="Output height preset: 720p, 1080p, or 4k."
    )
    aspect_ratio: AspectRatio = Field(
        "original", description="original (no crop), 16:9, 9:16, or 1:1 "
        "(center crop, per build spec trip-up #6).",
    )
    quality: Quality = Field(
        "standard", description="CRF preset: web (28), standard (23), high (18)."
    )
    force: bool = Field(
        False,
        description="Replace an existing file at output_path. Without it an "
        "existing file is a 409 — the UI's overwrite confirmation (spec 3f).",
    )


# ----------------------------------------------------------------------------
# output_path validation (build spec Phase 2c)
# ----------------------------------------------------------------------------

def _resolve_output_path(path_str: str) -> Path:
    """Validation chain for a client-supplied output path, ordered
    most-actionable-first like _resolve_video_path in routes/transcribe.py:
    non-empty → no `..` traversal → .mp4 extension → not a symlink →
    home-scope → parent exists → parent writable.

    The `..` and symlink checks run on the UNRESOLVED path: .resolve()
    erases both, and the point is to reject a request that *spells* a
    traversal or writes through a link — resolving first would let a
    symlink under home reach outside it unnoticed by the raw check (the
    home-scope check on the resolved path is the backstop).
    """
    if not path_str:
        raise _bad_request("output_path is required.")
    raw = Path(path_str).expanduser()
    if ".." in raw.parts:
        raise _bad_request("output_path must not contain '..' segments.")
    if raw.suffix.lower() != ".mp4":
        raise _bad_request(f"output_path must end in .mp4. Got: {raw.name!r}")
    if raw.is_symlink():
        raise _bad_request(
            f"output_path is a symlink — export to a regular file path instead: {raw}"
        )
    p = raw.resolve()

    home = Path.home().resolve()
    try:
        p.relative_to(home)
    except ValueError:
        raise _bad_request(
            f"output_path must be under your home directory ({home}). Got: {p}"
        )

    if not p.parent.is_dir():
        raise _bad_request(
            f"Output folder doesn't exist: {p.parent}. Choose an existing folder."
        )
    if not os.access(p.parent, os.W_OK):
        raise _bad_request(f"Output folder isn't writable: {p.parent}")
    return p


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _output_key(path: Path) -> str:
    """Comparison key for "do these two exports target the same physical
    file?". macOS's default APFS is case-insensitive and Unicode-normalizing,
    so a raw string compare misses final.mp4 vs Final.mp4 vs NFC/NFD café.mp4
    — two such concurrent exports would share one `.part` and corrupt each
    other. We normalize aggressively (NFC + casefold): over-matching on a
    case-sensitive volume only costs a spurious 409 the user waits out;
    under-matching corrupts output, so err toward matching."""
    return unicodedata.normalize("NFC", os.path.normcase(str(path))).casefold()


# ----------------------------------------------------------------------------
# Background task: runs the export and updates the job record
# ----------------------------------------------------------------------------

async def _run_export(
    job: Job, project: Project, output_path: Path, options: ExportOptions
) -> None:
    def on_progress(progress: float, message: str) -> None:
        # Same-event-loop mutation, safe (see routes/transcribe.py).
        job.progress = progress
        job.message = message
        job.touch()

    job.status = JobStatus.RUNNING
    job.touch()
    logger.info(
        "job %s started: export %s → %s", job.job_id, project.project_id, output_path.name
    )

    try:
        result = await export_video(
            project_path=project.path,
            output_path=output_path,
            options=options,
            progress_callback=on_progress,
            cancel_token=job.cancel_token,
        )
        job.status = JobStatus.COMPLETED
        job.progress = 1.0
        job.message = "Done"
        job.result = result_to_dict(result)
        logger.info(
            "job %s completed: %s (%.1fs output)",
            job.job_id, output_path.name, result.duration_seconds,
        )
    except ExportCancelled:
        job.status = JobStatus.CANCELLED
        job.message = "Cancelled"
        logger.info("job %s cancelled", job.job_id)
    except ExportRejected as e:
        # Rare — pre-validated in the POST handler — but filesystem state
        # can change between validate-and-go.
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
        _active_exports.pop(job.job_id, None)
        job.touch()


# ----------------------------------------------------------------------------
# Route
# ----------------------------------------------------------------------------

@router.post(
    "/export",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create an export job (returns immediately).",
)
async def create_export_job(
    req: ExportRequest,
    registry: JobRegistry = Depends(get_registry),
) -> dict[str, Any]:
    project = load_project(req.project_id)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {req.project_id!r} not found.",
        )

    if not project.transcript_path.is_file():
        raise _bad_request(
            "Project hasn't been transcribed yet — there's nothing to export."
        )

    # Defense in depth: the manifest's video_path was validated at project
    # create, but the file could have moved since.
    video_path = project.video_path
    if not video_path.is_file():
        raise _bad_request(
            f"Source video not found: {video_path}. "
            "It may have moved since the project was created."
        )

    output_path = _resolve_output_path(req.output_path)
    # samefile, not a string compare: the default macOS volume is
    # case-insensitive, so ~/Movies/Clip.mp4 IS ~/Movies/clip.mp4 (and a
    # hardlink is the same file under any name).
    if output_path == video_path.resolve() or (
        output_path.exists() and os.path.samefile(output_path, video_path)
    ):
        raise _bad_request(
            "output_path is the project's source video — exporting over the "
            "source would destroy it. Choose a different name."
        )

    # 400s come before the 409s: a request that can never succeed must not
    # first walk the user through an overwrite confirmation.
    write_srt = derive_write_srt(project.path)
    unsupported = burn_in_unsupported_reason(project.path, write_srt)
    if unsupported:
        raise _bad_request(unsupported)

    # -- 409s: concurrency (spec 4f) + overwrite confirmation (spec 3f) --
    target_key = _output_key(output_path)
    for jid, (pid, opath) in _active_exports.items():
        if pid == project.project_id:
            raise _conflict(
                f"This project already has an export in progress (job {jid}). "
                "Cancel it or wait for it to finish."
            )
        if _output_key(Path(opath)) == target_key:
            raise _conflict(f"Another export is already writing to {output_path}.")
    if len(_active_exports) >= MAX_CONCURRENT_EXPORTS:
        raise _conflict(
            f"{MAX_CONCURRENT_EXPORTS} exports are already running — "
            "wait for one to finish before starting another."
        )
    if output_path.exists() and not req.force:
        raise _conflict(
            f"{output_path} already exists. Retry with force=true to replace it."
        )
    # The SRT sidecar lands next to the MP4 under the same stem. An .srt that
    # is already there (possibly nothing to do with this app) needs the same
    # confirmation as the MP4 before it is overwritten.
    # Only when an SRT will really be written (captions exist).
    srt_sibling = output_path.with_suffix(".srt")
    if (
        write_srt and srt_sibling.exists() and not req.force
        and project_has_captions(project.path)
    ):
        raise _conflict(
            f"{srt_sibling} already exists and would be replaced by this "
            "export's captions. Retry with force=true to replace it."
        )

    # 4K gate, synchronously — the same check export_video runs, but a 400
    # now beats a failed job in a poll response later. The service re-checks
    # (single source of truth for the threshold is MIN_SOURCE_HEIGHT_FOR_4K).
    if req.resolution == "4k":
        try:
            source = probe_source(video_path)
        except ExportRejected as e:
            raise _bad_request(str(e))
        except Exception as e:  # noqa: BLE001 — env issue, e.g. ffprobe not on PATH
            # Without this, a missing/broken ffprobe would 500 here while the
            # identical breakage on a non-4K request degrades to a clean
            # FAILED job. Surface it as an actionable 400 instead.
            raise _bad_request(f"Couldn't probe the source video: {e}")
        if source.height < MIN_SOURCE_HEIGHT_FOR_4K:
            raise _bad_request(
                f"4K export needs a source at least {MIN_SOURCE_HEIGHT_FOR_4K}p tall "
                f"(this one is {source.height}p) — upscaling to 4K isn't real quality."
            )

    options = ExportOptions(
        resolution=req.resolution,
        aspect_ratio=req.aspect_ratio,
        quality=req.quality,
        write_srt=write_srt,
    )

    job = registry.create()
    _active_exports[job.job_id] = (project.project_id, str(output_path))
    job.task = asyncio.create_task(_run_export(job, project, output_path, options))
    return {"job_id": job.job_id, "status": job.status.value, "project_id": project.project_id}

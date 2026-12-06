"""In-memory job registry for the FastAPI sidecar (F1 Phase 2).

A job tracks a single transcription run. State transitions:

    queued → running → completed                 (happy path)
                     ↘ failed                    (error during run)
                     ↘ cancelling → cancelled    (DELETE while running)

`cancelling` is the transient state between "DELETE received" and "worker
reaped + output dir cleaned." The transition `cancelling → cancelled` is
performed by `_run_transcription` when its `TranscriptionCancelled`
handler runs. Clients should treat `cancelling` as non-terminal.

State is keyed by a short opaque `job_id`. The registry is a process-local
Dict — single-user, single-sidecar-process. If the sidecar restarts,
in-flight jobs are lost. This is acceptable for v1 per the F1 prompt.

TODO(post-v1): there's no background reaper for old jobs. For one user
importing one video at a time, the dict grows by ~10 entries/day — fine
for any session that doesn't span days. If multi-day sidecar sessions ever
become a thing (e.g., the user never quits the app), add a reaper that
drops `completed/failed/cancelled` jobs older than ~1 hour. Don't ship the
reaper preemptively — it's not earning its complexity yet.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger("textbased.jobs")


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"   # DELETE received; worker not yet reaped
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Terminal states — a job in any of these will never change again.
# CANCELLING is NOT terminal (it transitions to CANCELLED).
TERMINAL_STATUSES = frozenset({
    JobStatus.COMPLETED,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
})


@dataclass
class Job:
    job_id: str
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0
    message: str = ""
    error: str | None = None
    result: dict[str, Any] | None = None
    # Public so the route handler can `cancel_token.set()` on DELETE.
    cancel_token: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = field(default=None, repr=False)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_response(self) -> dict[str, Any]:
        """Serialize for the GET /jobs/{id} response. Stable shape — F1.6
        consumers (Angular polling) read these keys directly."""
        body: dict[str, Any] = {
            "job_id": self.job_id,
            "status": self.status.value,
            "progress": round(self.progress, 4),
            "message": self.message,
            "created_at": round(self.created_at, 3),
            "updated_at": round(self.updated_at, 3),
        }
        if self.error is not None:
            body["error"] = self.error
        if self.result is not None:
            body["result"] = self.result
        return body

    def touch(self) -> None:
        self.updated_at = time.time()


class JobRegistry:
    """Process-local Dict[str, Job]. Single-user, single-process — no lock
    needed because every mutation happens on the asyncio event loop thread."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}

    def create(self) -> Job:
        # 48 bits of entropy — enough for a single-user app, short enough to
        # paste into a URL. secrets is preferred over uuid4 for opaqueness.
        job_id = secrets.token_hex(6)
        # Guard against (astronomical) collisions in long-lived sessions.
        while job_id in self._jobs:
            job_id = secrets.token_hex(6)
        job = Job(job_id=job_id)
        self._jobs[job_id] = job
        logger.info("job %s created", job_id)
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def all(self) -> list[Job]:
        return list(self._jobs.values())


# Module-level singleton. The FastAPI app holds the same instance via
# `Depends(get_registry)` so route handlers don't reach into globals.
_registry = JobRegistry()


def get_registry() -> JobRegistry:
    return _registry

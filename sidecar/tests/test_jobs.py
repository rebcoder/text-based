"""Pure-logic tests for `sidecar.app.services.jobs`.

The JobRegistry is a process-local Dict that backs the in-flight
transcription jobs. We check:
- ID generation (uniqueness, length, hex-ness)
- Lookup semantics (existing, unknown, listing)
- `Job.to_response` shape (the contract consumed by the Angular poller)
- State-machine constants (terminal vs non-terminal, no surprises)
"""
from __future__ import annotations

import asyncio
import re
from typing import Iterable

import pytest

from sidecar.app.services.jobs import (
    Job,
    JobRegistry,
    JobStatus,
    TERMINAL_STATUSES,
)


# ---------------------------------------------------------------------------
# JobRegistry
# ---------------------------------------------------------------------------

class TestJobRegistry:
    def test_create_returns_queued_job(self) -> None:
        reg = JobRegistry()
        job = reg.create()
        assert job.status is JobStatus.QUEUED
        assert job.progress == 0.0
        assert job.error is None
        assert job.result is None

    def test_create_generates_unique_ids(self) -> None:
        reg = JobRegistry()
        ids = {reg.create().job_id for _ in range(100)}
        assert len(ids) == 100

    def test_job_id_is_12_hex_chars(self) -> None:
        """Per `secrets.token_hex(6)` — 6 bytes → 12 hex characters.
        The job_id ends up in URLs so changing this length is a
        breaking contract."""
        job = JobRegistry().create()
        assert re.fullmatch(r"[0-9a-f]{12}", job.job_id), job.job_id

    def test_get_returns_existing_job(self) -> None:
        reg = JobRegistry()
        created = reg.create()
        assert reg.get(created.job_id) is created

    def test_get_returns_none_for_unknown_id(self) -> None:
        reg = JobRegistry()
        assert reg.get("deadbeefdead") is None

    def test_all_returns_every_job_in_registry(self) -> None:
        reg = JobRegistry()
        jobs = [reg.create() for _ in range(3)]
        assert {j.job_id for j in reg.all()} == {j.job_id for j in jobs}

    def test_independent_registries_dont_share_state(self) -> None:
        a = JobRegistry()
        b = JobRegistry()
        ja = a.create()
        assert b.get(ja.job_id) is None


# ---------------------------------------------------------------------------
# Job behaviour
# ---------------------------------------------------------------------------

class TestJob:
    def test_to_response_shape_is_stable(self) -> None:
        """Angular's poller reads these keys directly; renames here
        break the editor + transcription progress UIs."""
        job = Job(job_id="abc123", status=JobStatus.RUNNING, progress=0.42, message="halfway")
        body = job.to_response()
        assert set(body.keys()) >= {
            "job_id", "status", "progress", "message", "created_at", "updated_at",
        }
        assert body["status"] == "running"
        assert body["progress"] == 0.42

    def test_to_response_omits_error_when_none(self) -> None:
        body = Job(job_id="x", status=JobStatus.QUEUED).to_response()
        assert "error" not in body

    def test_to_response_includes_error_when_set(self) -> None:
        job = Job(job_id="x", status=JobStatus.FAILED, error="something broke")
        body = job.to_response()
        assert body["error"] == "something broke"

    def test_to_response_omits_result_when_none(self) -> None:
        body = Job(job_id="x", status=JobStatus.RUNNING).to_response()
        assert "result" not in body

    def test_to_response_includes_result_when_set(self) -> None:
        job = Job(
            job_id="x",
            status=JobStatus.COMPLETED,
            result={"word_count": 321, "language": "en"},
        )
        body = job.to_response()
        assert body["result"]["word_count"] == 321

    def test_progress_is_rounded_in_response(self) -> None:
        """Avoids 0.4200000001 leaking into the JSON wire."""
        body = Job(job_id="x", status=JobStatus.RUNNING, progress=0.4200000001).to_response()
        assert body["progress"] == 0.42

    def test_touch_advances_updated_at(self) -> None:
        import time
        job = Job(job_id="x", status=JobStatus.RUNNING)
        before = job.updated_at
        time.sleep(0.01)
        job.touch()
        assert job.updated_at > before

    def test_cancel_token_is_distinct_per_job(self) -> None:
        a = Job(job_id="a", status=JobStatus.QUEUED)
        b = Job(job_id="b", status=JobStatus.QUEUED)
        a.cancel_token.set()
        assert not b.cancel_token.is_set()


# ---------------------------------------------------------------------------
# State machine constants
# ---------------------------------------------------------------------------

class TestStateMachine:
    def test_status_values_match_wire_strings(self) -> None:
        """Wire format compatibility — Angular's `JobStatus` type alias
        in sidecar.types.ts must stay in lockstep with these strings."""
        expected = {
            JobStatus.QUEUED: "queued",
            JobStatus.RUNNING: "running",
            JobStatus.CANCELLING: "cancelling",
            JobStatus.COMPLETED: "completed",
            JobStatus.FAILED: "failed",
            JobStatus.CANCELLED: "cancelled",
        }
        for enum_val, wire in expected.items():
            assert enum_val.value == wire, f"{enum_val.name}: {enum_val.value} != {wire}"

    def test_terminal_statuses_contains_only_real_terminals(self) -> None:
        assert TERMINAL_STATUSES == frozenset({
            JobStatus.COMPLETED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        })

    def test_cancelling_is_explicitly_not_terminal(self) -> None:
        """CANCELLING → CANCELLED is the transition (ADR 0007). DELETE
        on a cancelling job is idempotent — relies on this not being
        terminal so the route handler can do extra work."""
        assert JobStatus.CANCELLING not in TERMINAL_STATUSES

    def test_queued_and_running_are_not_terminal(self) -> None:
        for non_terminal in (JobStatus.QUEUED, JobStatus.RUNNING):
            assert non_terminal not in TERMINAL_STATUSES

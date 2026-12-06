"""F4 audio cleanup service — "Reduce background noise".

A single ffmpeg pass that decodes the source video's audio, runs it through
the `afftdn` (adaptive FFT denoiser) filter, and writes `enhanced.wav` beside
the project's other artifacts. The original is never touched (PRD §F4.6).

Why this is far simpler than `transcribe.py`: there is no heavyweight Python
model to host, so no spawned worker / process-group dance. It's just ffmpeg,
which we drive as an asyncio subprocess and cancel by killing directly.

Engine choice (afftdn over Resemble Enhance) and the honest "noise reduction,
not generative studio sound" framing are documented in ADR 0009. The filter
string here is the exact one the `samples/f4-audio-comparison/` clips were
validated against — keep them in sync so what ships matches what was judged.

`enhance_audio` is the public entry point; CLI and HTTP layers both call it
the same way, mirroring `transcribe`.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Awaitable, Callable

from sidecar.app.services.transcribe import (
    TranscriptionRejected,
    _probe_duration_seconds,
    _validate_input,
)

from sidecar.app.services import reaper

logger = logging.getLogger("textbased.audio_enhance")

ENHANCED_FILENAME = "enhanced.wav"

# afftdn parameters — see ADR 0009. nr = noise reduction (dB), nf = noise
# floor (dB). This exact string is what `samples/f4-audio-comparison/` was
# measured/listened against; changing it invalidates that validation.
DEFAULT_AFFTDN_FILTER = "afftdn=nr=12:nf=-25"


@dataclass
class EnhancementResult:
    enhanced_path: Path
    source_duration_seconds: float
    output_duration_seconds: float
    filter_used: str


class AudioEnhanceCancelled(RuntimeError):
    pass


class AudioEnhanceRejected(ValueError):
    """Source didn't pass pre-flight validation. Message is user-actionable."""


ProgressCallback = Callable[[float, str], None]
AsyncProgressCallback = Callable[[float, str], Awaitable[None]]


# ----------------------------------------------------------------------------
# Validation (same constraints as transcription — same source file)
# ----------------------------------------------------------------------------

def _validate_source(video_path: Path) -> float:
    """Return source duration_seconds, or raise AudioEnhanceRejected.

    Reuses transcription's `_validate_input` (identical MP4/MOV + size +
    duration rules — it's the same source video) and translates its
    exception type so F4 callers catch one thing."""
    try:
        return _validate_input(video_path)
    except TranscriptionRejected as e:
        raise AudioEnhanceRejected(str(e)) from e


# ----------------------------------------------------------------------------
# Public entry point
# ----------------------------------------------------------------------------

async def enhance_audio(
    video_path: Path,
    output_dir: Path,
    progress_callback: ProgressCallback,
    cancel_token: asyncio.Event,
    *,
    filter_spec: str = DEFAULT_AFFTDN_FILTER,
) -> EnhancementResult:
    """Denoise the source audio into `<output_dir>/enhanced.wav`.

    Progress callback receives (fraction in 0..1, status_message). The job is
    a single ffmpeg pass, so progress is driven entirely by ffmpeg's
    `-progress pipe:1` `out_time_us` against the known source duration.

    Cancellation: `cancel_token` is polled while reading ffmpeg's progress;
    on set, the ffmpeg process (its own session) is terminated and any
    partial enhanced.wav is removed before raising AudioEnhanceCancelled.
    """
    video_path = video_path.resolve()
    output_dir = output_dir.resolve()

    source_duration = _validate_source(video_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    enhanced_path = output_dir / ENHANCED_FILENAME

    progress_callback(0.0, "Preparing...")
    # Bail before spawning ffmpeg if we're already cancelled — keeps the
    # "cancel before start" path deterministic (no race with a fast job).
    if cancel_token.is_set():
        raise AudioEnhanceCancelled("Audio enhancement was cancelled.")
    # Start clean — a leftover from a cancelled prior run must not masquerade
    # as this run's output if ffmpeg fails before writing.
    if enhanced_path.exists():
        enhanced_path.unlink()

    duration_us = max(int(source_duration * 1_000_000), 1)
    cmd = [
        "ffmpeg",
        "-y", "-nostdin",
        "-i", str(video_path),
        "-vn",
        "-af", filter_spec,
        "-acodec", "pcm_s16le",
        "-progress", "pipe:1",
        "-loglevel", "error",
        str(enhanced_path),
    ]

    # start_new_session so a cancel can clean up the process tree if ffmpeg
    # ever spawns helpers; for this op it has no children, but the session
    # makes the kill unambiguous (consistent with ADR 0007's intent).
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    logger.info("ffmpeg afftdn pid=%s started for %s", proc.pid, video_path.name)
    # Don't outlive the sidecar, and don't leave a half-written file that
    # looks like finished audio (see reaper.py).
    reaper.watch(proc.pid, [enhanced_path])

    # Cancellation runs in a side task that kills ffmpeg when the token
    # flips. We deliberately do NOT wrap readline() in wait_for: cancelling
    # the read coroutine hundreds of times a second races with data arrival
    # and made these jobs flaky. Killing the process ends stdout cleanly and
    # the `async for` below drains to EOF on its own.
    cancelled = False

    async def _watch_cancel() -> None:
        nonlocal cancelled
        while not cancel_token.is_set():
            await asyncio.sleep(0.1)
        cancelled = True
        await _terminate(proc)

    watcher = asyncio.create_task(_watch_cancel())
    assert proc.stdout is not None
    try:
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            # ffmpeg 8.x labels microseconds as out_time_ms; we read
            # out_time_us, same value, unambiguous (see transcribe.py).
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                frac = min(us / duration_us, 1.0)
                progress_callback(
                    round(0.02 + frac * 0.96, 4), "Reducing background noise..."
                )
        await proc.wait()
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
        if proc.returncode is None:
            await _terminate(proc)
        reaper.release(proc.pid)

    if cancelled or cancel_token.is_set():
        _cleanup_partial(enhanced_path)
        raise AudioEnhanceCancelled("Audio enhancement was cancelled.")
    if proc.returncode != 0:
        stderr = (await proc.stderr.read()).decode(errors="replace").strip() if proc.stderr else ""
        _cleanup_partial(enhanced_path)
        raise RuntimeError(
            f"ffmpeg failed (exit {proc.returncode}) enhancing audio from "
            f"{video_path.name}. Details: {stderr[:300] or '<no stderr>'}"
        )
    if not enhanced_path.exists() or enhanced_path.stat().st_size == 0:
        _cleanup_partial(enhanced_path)
        raise RuntimeError(
            f"ffmpeg produced no enhanced audio for {video_path.name} — the "
            "file may have no audio track or be corrupted."
        )

    output_duration = _probe_duration_seconds(enhanced_path)
    progress_callback(1.0, "Done")
    logger.info(
        "audio enhancement complete: %s (%.2fs source, %.2fs output)",
        enhanced_path.name, source_duration, output_duration,
    )
    return EnhancementResult(
        enhanced_path=enhanced_path,
        source_duration_seconds=round(source_duration, 3),
        output_duration_seconds=round(output_duration, 3),
        filter_used=filter_spec,
    )


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """Kill the ffmpeg session: SIGTERM, brief grace, then SIGKILL."""
    if proc.returncode is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        try:
            proc.terminate()
        except ProcessLookupError:
            return
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except asyncio.TimeoutError:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()


def _cleanup_partial(enhanced_path: Path) -> None:
    """Drop a partial/failed enhanced.wav so a half-written file never gets
    mistaken for a completed enhancement (mirrors transcribe's leftover-wav
    tidy)."""
    if enhanced_path.exists():
        try:
            enhanced_path.unlink()
        except OSError:
            pass


# Convenience for the CLI/HTTP layers: convert an EnhancementResult to a
# JSON-friendly dict (mirrors transcribe.result_to_dict).
def result_to_dict(r: EnhancementResult) -> dict:
    d = asdict(r)
    d["enhanced_path"] = str(r.enhanced_path)
    return d

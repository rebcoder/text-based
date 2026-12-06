"""F1 transcription service.

Pure-Python interface that:
  - Extracts audio from a video file with ffmpeg (progress-aware).
  - Runs WhisperX on a separate process group (so cancellation kills the
    whole subtree, including ffmpeg children).
  - Streams progress through an asyncio.Event + multiprocessing.Queue pair.
  - Writes transcript.json in the M0.5 schema and filtered_hallucinations.json
    for segments suppressed by the heuristic in F1's trip-up #10.

The transcribe coroutine is the public entry point. CLI and HTTP layers both
call it the same way.
"""
from __future__ import annotations

import asyncio
import json
import logging
import multiprocessing as mp
import os
import queue as queue_mod
import signal
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Awaitable, Callable

logger = logging.getLogger("textbased.transcribe")

# F1 validation limits (PRD §F1.2 / F1.3)
MAX_SIZE_BYTES = 5 * 1024 * 1024 * 1024
MAX_DURATION_SECONDS = 2 * 60 * 60
ALLOWED_EXTENSIONS = {".mp4", ".mov"}

WHISPERX_SAMPLE_RATE = 16000  # private contract, see ADR 0005

# Hallucination phrases — known Whisper failure modes on silent / low-energy
# audio. See F1 trip-up #10 and OpenAI Whisper issue tracker for the canonical
# list. Conservative: applied only when paired with low confidence so legit
# uses of these phrases survive.
HALLUCINATION_PHRASES: frozenset[str] = frozenset({
    "thank you for watching",
    "thanks for watching",
    "thank you so much for watching",
    "subscribe to my channel",
    "please subscribe",
    "like and subscribe",
    "see you in the next video",
    "see you next time",
    "thank you",
})


# Sentinel for "worker is done emitting" — must be picklable.
class _Sentinel:
    pass


_DONE = _Sentinel()


@dataclass
class ProgressUpdate:
    progress: float
    message: str


@dataclass
class TranscriptionResult:
    transcript_path: Path
    language: str
    duration_seconds: float
    word_count: int
    filtered_segment_count: int


class TranscriptionCancelled(RuntimeError):
    pass


class TranscriptionRejected(ValueError):
    """File didn't pass pre-flight validation. Message is user-actionable."""


ProgressCallback = Callable[[float, str], None]
AsyncProgressCallback = Callable[[float, str], Awaitable[None]]


# ----------------------------------------------------------------------------
# Pre-flight validation (PRD §F1.1, F1.2, F1.3)
# ----------------------------------------------------------------------------

def _validate_input(video_path: Path) -> float:
    """Return duration_seconds if the file is acceptable; raise otherwise."""
    if not video_path.is_file():
        raise TranscriptionRejected(
            f"File not found: {video_path}. Check the path and try again."
        )
    if video_path.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise TranscriptionRejected(
            f"TextBased supports MP4 and MOV files only "
            f"(got {video_path.suffix or 'no extension'}). "
            "Re-export from your editor as MP4 and try again."
        )
    size = video_path.stat().st_size
    if size > MAX_SIZE_BYTES:
        raise TranscriptionRejected(
            f"This file is {size / 1024 / 1024 / 1024:.1f} GB. "
            "TextBased's per-video limit is 5 GB — try trimming or "
            "re-exporting at a lower bitrate."
        )
    duration = _probe_duration_seconds(video_path)
    if duration > MAX_DURATION_SECONDS:
        raise TranscriptionRejected(
            f"This video is {duration / 60:.0f} minutes long. "
            "TextBased's per-video limit is 2 hours — split it into "
            "shorter clips and import them separately."
        )
    if duration <= 0:
        raise TranscriptionRejected(
            f"Couldn't read a valid duration from {video_path.name}. "
            "The file may be corrupted or have no audio track — try "
            "re-exporting from your camera."
        )
    return duration


def _probe_duration_seconds(video_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise TranscriptionRejected(
            f"Couldn't read {video_path.name} — ffprobe says: "
            f"{(e.stderr or str(e)).strip()[:200]}"
        ) from e
    raw = out.stdout.strip()
    return float(raw) if raw else 0.0


# ----------------------------------------------------------------------------
# Hallucination filter (F1 trip-up #10)
# ----------------------------------------------------------------------------

def is_likely_hallucination(segment: dict) -> bool:
    """Heuristic — phrase list + confidence + position. v1 only."""
    words = segment.get("words") or []
    if not words:
        return False
    text = (segment.get("text") or "").lower().strip().rstrip(".,!?")
    confidences = [
        float(w.get("score") if w.get("score") is not None else w.get("confidence", 0.0))
        for w in words
    ]
    avg_conf = sum(confidences) / len(confidences)
    if text in HALLUCINATION_PHRASES and avg_conf < 0.5:
        return True
    if avg_conf < 0.3 and float(segment.get("start", 99.0)) < 2.0:
        return True
    return False


# ----------------------------------------------------------------------------
# Public entry point
# ----------------------------------------------------------------------------

async def transcribe(
    video_path: Path,
    output_dir: Path,
    progress_callback: ProgressCallback,
    cancel_token: asyncio.Event,
    *,
    language: str | None = None,
) -> TranscriptionResult:
    """Extract audio + transcribe + align + filter + persist.

    See ADR 0007 for the cancellation model. Progress callback receives
    (fraction in 0..1, status_message) updates at least every 1.5s.

    `language` forces the transcription language ("en" / "hi"). When None
    (the default), WhisperX auto-detects.
    """
    video_path = video_path.resolve()
    output_dir = output_dir.resolve()

    duration_seconds = _validate_input(video_path)
    output_dir.mkdir(parents=True, exist_ok=True)

    progress_callback(0.0, "Preparing...")

    # spawn (not fork) so the worker doesn't inherit a half-initialized
    # event loop / asyncio task tree from the parent.
    ctx = mp.get_context("spawn")
    progress_q: mp.Queue = ctx.Queue()
    result_q: mp.Queue = ctx.Queue()
    proc = ctx.Process(
        target=_worker_main,
        args=(
            str(video_path),
            str(output_dir),
            duration_seconds,
            progress_q,
            result_q,
            language,
        ),
        daemon=False,
    )
    proc.start()
    logger.info("transcription worker pid=%d started for %s", proc.pid, video_path.name)

    last_progress = 0.0
    worker_done = False

    try:
        # Poll the progress queue with non-blocking `get_nowait()` + an
        # `await asyncio.sleep(0.1)` between drains. A blocking
        # `progress_q.get(timeout=...)` here freezes the asyncio event
        # loop, which means caller-scheduled tasks (cancel watchdogs, HTTP
        # poll handlers) starve and `cancel_token.is_set()` never observes
        # the bit being flipped. Don't replace this with a synchronous
        # timed-get without re-running the cancel-after-N path.
        while not worker_done:
            drained_any = False
            while True:
                try:
                    item = progress_q.get_nowait()
                except queue_mod.Empty:
                    break
                drained_any = True
                if isinstance(item, ProgressUpdate):
                    # Monotonic: WhisperX's stages occasionally emit out-of-
                    # order updates due to thread scheduling; a regressing
                    # bar reads as a bug.
                    if item.progress >= last_progress:
                        last_progress = item.progress
                        progress_callback(item.progress, item.message)
                elif item is _DONE:
                    worker_done = True
                    break

            if cancel_token.is_set():
                logger.info("cancel requested; terminating worker pid=%d", proc.pid)
                # Off the event loop: the grace period sleeps for up to 5s.
                await asyncio.to_thread(_terminate_process_group, proc)
                raise TranscriptionCancelled("Transcription was cancelled.")

            if worker_done:
                break

            if not proc.is_alive() and not drained_any:
                # Worker exited without sending _DONE — it crashed before
                # the finally block. The exception (if any) is on result_q.
                break

            await asyncio.sleep(0.1)

        # Worker has exited (or sentinel received). Pull the result.
        try:
            result = result_q.get(timeout=5)
        except queue_mod.Empty:
            raise RuntimeError(
                "Transcription worker exited without producing a result. "
                "Check sidecar logs."
            )

        if isinstance(result, BaseException):
            raise result

        progress_callback(1.0, "Done")
        logger.info(
            "transcription complete: %d words, %d filtered segments",
            result.word_count,
            result.filtered_segment_count,
        )
        return result
    finally:
        if proc.is_alive():
            await asyncio.to_thread(_terminate_process_group, proc)
        proc.join(timeout=5)
        # Tidy: if the worker died (cancelled or crashed) before writing
        # transcript.json, drop the intermediate audio file so the output
        # dir doesn't hold a partial-state artifact. We use the absence of
        # transcript.json as the "completed" signal because that's the
        # last thing the worker writes.
        leftover_wav = output_dir / "audio.16khz.wav"
        if leftover_wav.exists() and not (output_dir / "transcript.json").exists():
            try:
                leftover_wav.unlink()
            except OSError:
                pass
        # Close IPC channels so the resource_tracker daemon doesn't grumble
        # about leaked semaphores when the parent exits.
        for q in (progress_q, result_q):
            try:
                q.close()
                q.join_thread()
            except Exception:  # noqa: BLE001 — best-effort cleanup
                pass


def _terminate_process_group(proc: mp.Process) -> None:
    """Kill the worker's whole process group. See ADR 0007."""
    if proc.pid is None:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    # The worker only becomes its own group leader once it reaches
    # os.setsid(), after the spawn bootstrap. Until then it is still in OUR
    # process group, and killpg would take down the sidecar itself (and
    # anything else sharing the group). Signal just the worker in that case.
    own_group = pgid == os.getpgrp()

    def _signal(sig: int) -> None:
        if own_group:
            os.kill(proc.pid, sig)  # type: ignore[arg-type]
        else:
            os.killpg(pgid, sig)

    try:
        _signal(signal.SIGTERM)
    except ProcessLookupError:
        return
    # Grace period.
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if not proc.is_alive():
            return
        time.sleep(0.1)
    # Hard kill.
    try:
        _signal(signal.SIGKILL)
    except ProcessLookupError:
        pass


def _exit_when_parent_dies() -> None:
    """Worker-side watchdog: if the sidecar dies (app quit, crash, SIGKILL)
    the worker is reparented and would otherwise keep transcribing for
    minutes with nobody listening. Same contract as the sidecar's own parent
    watcher in main.py."""
    # The pid recorded at spawn time, not os.getppid() now: if the sidecar is
    # already gone by the time we get here, getppid() would return the
    # adopter and we would never notice.
    spawner = mp.parent_process()
    parent = spawner.pid if spawner is not None else os.getppid()
    while True:
        if os.getppid() != parent:
            try:
                os.killpg(os.getpgrp(), signal.SIGKILL)  # ffmpeg children too
            finally:
                os._exit(1)
        time.sleep(0.5)


# ----------------------------------------------------------------------------
# Worker (runs in a spawned child process)
# ----------------------------------------------------------------------------

def _worker_main(
    video_path_str: str,
    output_dir_str: str,
    duration_seconds: float,
    progress_q: mp.Queue,
    result_q: mp.Queue,
    language: str | None,
) -> None:
    # Become process group leader so the parent can killpg() the whole subtree.
    try:
        os.setsid()
        is_group_leader = True
    except OSError:
        is_group_leader = False
    if is_group_leader:
        threading.Thread(
            target=_exit_when_parent_dies, daemon=True, name="parent-watcher"
        ).start()

    video_path = Path(video_path_str)
    output_dir = Path(output_dir_str)
    wav_path = output_dir / "audio.16khz.wav"

    def post(progress: float, message: str) -> None:
        try:
            progress_q.put(ProgressUpdate(progress, message), block=False)
        except (queue_mod.Full, BrokenPipeError, EOFError):
            pass

    try:
        # ---- 1. Audio extraction (0 - 10%) ----
        post(0.0, "Extracting audio...")
        _extract_audio_with_progress(
            video_path,
            wav_path,
            duration_seconds,
            lambda f: post(0.0 + f * 0.10, "Extracting audio..."),
        )
        post(0.10, "Audio extracted")

        # ---- 2. Model load (10 - 15%) ----
        post(0.10, "Loading transcription model...")
        # Import inside the worker so the parent stays lightweight.
        import whisperx  # type: ignore[import-not-found]
        transcribe_device, align_device, compute_type = _pick_devices()
        load_kwargs: dict = {
            "device": transcribe_device,
            "compute_type": compute_type,
        }
        if language is not None:
            # When forced, whisperx skips its detection pass and reflects the
            # forced code back in asr_result["language"], which downstream
            # alignment uses to pick the right wav2vec2 head.
            load_kwargs["language"] = language
        with _ticking_progress(progress_q, 0.10, 0.15, expected_seconds=6.0, status="Loading transcription model..."):
            model = whisperx.load_model("medium", **load_kwargs)
        post(0.15, "Model loaded")

        # ---- 3. Transcribe (15 - 85%) ----
        post(0.15, "Transcribing speech...")
        audio = whisperx.load_audio(str(wav_path))
        # ASR on CPU is ~1.0x realtime; budget the duration accordingly.
        with _ticking_progress(
            progress_q, 0.15, 0.85,
            expected_seconds=max(duration_seconds, 5.0),
            status="Transcribing speech...",
        ):
            asr_result = model.transcribe(audio, batch_size=8)
        post(0.85, "Aligning word timestamps...")

        # ---- 4. Align (85 - 100%) ----
        language = asr_result.get("language", "en")
        with _ticking_progress(
            progress_q, 0.85, 0.98,
            expected_seconds=max(duration_seconds * 0.10, 2.0),
            status="Aligning word timestamps...",
        ):
            align_model, align_metadata = whisperx.load_align_model(
                language_code=language, device=align_device
            )
            aligned = whisperx.align(
                asr_result["segments"],
                align_model,
                align_metadata,
                audio,
                device=align_device,
                return_char_alignments=False,
            )

        # ---- 5. Filter + persist ----
        post(0.98, "Filtering and writing transcript...")
        segments = aligned.get("segments") or []
        kept: list[dict] = []
        filtered: list[dict] = []
        for seg in segments:
            (filtered if is_likely_hallucination(seg) else kept).append(seg)

        words: list[dict] = []
        for seg in kept:
            for w in seg.get("words") or []:
                if w.get("start") is None or w.get("end") is None:
                    # WhisperX sometimes leaves boundary tokens unaligned;
                    # skip them rather than fabricate timestamps.
                    continue
                conf_raw = w.get("score") if w.get("score") is not None else w.get("confidence", 0.0)
                words.append({
                    "text": (w.get("word") or "").strip(),
                    "start": round(float(w["start"]), 3),
                    "end": round(float(w["end"]), 3),
                    "confidence": round(float(conf_raw), 3),
                })

        transcript = {
            "language": language,
            "duration_seconds": round(len(audio) / WHISPERX_SAMPLE_RATE, 3),
            "words": words,
        }
        transcript_path = output_dir / "transcript.json"
        transcript_path.write_text(json.dumps(transcript, indent=2))

        if filtered:
            (output_dir / "filtered_hallucinations.json").write_text(
                json.dumps({"segments": filtered}, indent=2)
            )

        # ---- F3: run filler detection on the just-written transcript ----
        # Import inside the worker so the parent doesn't pay the import
        # cost. Cheap relative to WhisperX itself; we don't bother with
        # a separate progress band.
        try:
            from sidecar.app.services.filler_detect import (
                DEFAULT_FILLERS,
                detect_fillers,
            )
            from sidecar.app.services.settings import (
                get_active_filler_list,
                read_settings,
            )
            # v1.1 A2: resolved language selects the lists (hi adds Devanagari).
            active_list = get_active_filler_list(
                read_settings(), language=transcript.get("language", "en")
            )
            filler_matches = detect_fillers(transcript, filler_list=active_list)
            _write_fillers_json(output_dir, filler_matches, active_list)
        except Exception as e:  # noqa: BLE001 — filler detection is best-effort
            # Detection failure shouldn't fail the whole transcription.
            # transcript.json is already written; the user can hit
            # POST /projects/{id}/fillers/detect later to retry.
            logger.warning("filler detection skipped: %s", e)

        # Clean up the intermediate WAV (we don't need it after alignment).
        try:
            wav_path.unlink()
        except OSError:
            pass

        post(1.0, "Done")
        result_q.put(
            TranscriptionResult(
                transcript_path=transcript_path,
                language=transcript["language"],
                duration_seconds=transcript["duration_seconds"],
                word_count=len(words),
                filtered_segment_count=len(filtered),
            )
        )
    except BaseException as exc:  # noqa: BLE001 — propagate to parent
        result_q.put(exc)
    finally:
        try:
            progress_q.put(_DONE, block=False)
        except (queue_mod.Full, BrokenPipeError, EOFError):
            pass


# ----------------------------------------------------------------------------
# Stage helpers
# ----------------------------------------------------------------------------

class _ticking_progress:
    """Context manager: emit smooth progress estimates while a blocking call
    runs. WhisperX has no internal callback; we interpolate from wall time."""

    def __init__(
        self,
        progress_q: mp.Queue,
        start_pct: float,
        end_pct: float,
        expected_seconds: float,
        status: str,
        tick_seconds: float = 1.0,
    ) -> None:
        self.q = progress_q
        self.start_pct = start_pct
        self.end_pct = end_pct
        self.expected_seconds = max(expected_seconds, 0.5)
        self.status = status
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "_ticking_progress":
        self._thread = threading.Thread(target=self._tick, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _tick(self) -> None:
        t0 = time.monotonic()
        while not self._stop.is_set():
            elapsed = time.monotonic() - t0
            frac = min(elapsed / self.expected_seconds, 0.99)
            pct = self.start_pct + (self.end_pct - self.start_pct) * frac
            try:
                self.q.put(ProgressUpdate(pct, self.status), block=False)
            except (queue_mod.Full, BrokenPipeError, EOFError):
                return
            self._stop.wait(timeout=self.tick_seconds)


def _pick_devices() -> tuple[str, str, str]:
    """(transcribe_device, align_device, compute_type) — see ADR 0005."""
    try:
        import torch  # type: ignore[import-not-found]
        if torch.cuda.is_available():
            return "cuda", "cuda", "float16"
    except Exception:  # noqa: BLE001
        pass
    return "cpu", "cpu", "int8"


def _extract_audio_with_progress(
    video_path: Path,
    wav_path: Path,
    duration_seconds: float,
    progress_cb: Callable[[float], None],
) -> None:
    """Mux audio to a 16kHz mono WAV. Uses `-progress pipe:1` for clean
    machine-readable progress output (see F1 trip-up #3)."""
    if wav_path.exists():
        wav_path.unlink()

    duration_us = max(int(duration_seconds * 1_000_000), 1)
    cmd = [
        "ffmpeg",
        "-y", "-nostdin",
        "-i", str(video_path),
        "-vn",
        "-ac", "1",
        "-ar", str(WHISPERX_SAMPLE_RATE),
        "-acodec", "pcm_s16le",
        "-progress", "pipe:1",
        "-loglevel", "error",
        str(wav_path),
    ]
    # NOTE: ffmpeg 8.x emits `out_time_ms=<microseconds>` despite the key
    # name. We read `out_time_us` instead — same value, unambiguous.
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                progress_cb(min(us / duration_us, 1.0))
            elif line == "progress=end":
                break
        proc.wait(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError(
            f"ffmpeg timed out extracting audio from {video_path.name}"
        )

    if proc.returncode != 0:
        stderr = (proc.stderr.read() if proc.stderr else "").strip()
        raise RuntimeError(
            f"ffmpeg failed (exit {proc.returncode}) extracting audio from "
            f"{video_path.name}. Details: {stderr[:300] or '<no stderr>'}"
        )
    if not wav_path.exists() or wav_path.stat().st_size == 0:
        raise RuntimeError(
            f"ffmpeg produced no audio for {video_path.name} — the file may "
            "have no audio track or be corrupted."
        )


# Convenience for the CLI/HTTP layers: convert a TranscriptionResult to a
# JSON-friendly dict.
def result_to_dict(r: TranscriptionResult) -> dict:
    d = asdict(r)
    d["transcript_path"] = str(r.transcript_path)
    return d


def _write_fillers_json(
    output_dir: Path,
    matches: list,
    filler_list_used: list[str],
) -> None:
    """Serialize detected fillers into the canonical fillers.json shape.

    Each match gets a stable `id` here (uuid4 hex, 12 chars) and starts
    with `accepted=None`. The F3 modal will flip `accepted` to True/False
    when the user reviews. See projects.DEFAULT_FILLERS_PAYLOAD for the
    full schema.
    """
    import secrets
    import datetime as dt

    payload = {
        "version": 1,
        "detected_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "filler_list_used": list(filler_list_used),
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
    (output_dir / "fillers.json").write_text(json.dumps(payload, indent=2))

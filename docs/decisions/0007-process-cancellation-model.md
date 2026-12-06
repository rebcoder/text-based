# ADR 0007: Process-group cancellation for the transcription worker

**Status:** Accepted
**Date:** 2026-05-11

## Context

F1's `transcribe()` coroutine needs to be cancellable cleanly. The realities:

1. **WhisperX is synchronous and holds the GIL.** Calling `model.transcribe(...)`
   inside the asyncio event loop blocks it. The job runs for minutes (1.0× realtime
   on CPU for a 10-min video).
2. **`asyncio.Event` can't interrupt a synchronous call.** Setting an event from
   the parent doesn't get noticed by Python code that's deep inside C extensions
   (faster-whisper / ctranslate2 / torch).
3. **The worker shells out to ffmpeg** for audio extraction. If we kill only the
   Python worker, ffmpeg becomes orphaned and keeps consuming CPU.
4. **F1 acceptance criterion #5:** "Cancelling transcription mid-run cleans up
   properly — no orphaned Python processes, no half-written files."

Threads inside the same process don't help — Python threading can't preempt a
C-extension call, and the GIL is held the entire time. Whatever isolation
mechanism we use must be at the OS-process level.

## Decision

**One process per in-flight transcription, run as its own POSIX process group.**

### The shape

```
parent (FastAPI sidecar / CLI)
└── transcribe-worker  (mp.Process, pgid = self.pid)
    └── ffmpeg          (inherits pgid from worker)
```

- Worker spawned with `multiprocessing.get_context("spawn").Process(...)` —
  `spawn` (not `fork`) so the worker doesn't inherit a half-initialized
  asyncio loop, torch handles, or other parent state.
- Worker's first line is `os.setsid()`, making it the leader of a new process
  group + session.
- ffmpeg, started by the worker via `subprocess.Popen`, inherits that pgid.
- To cancel: parent calls `os.killpg(os.getpgid(worker.pid), SIGTERM)`. The
  kernel delivers SIGTERM to every process in that group — worker AND ffmpeg.
  After a 5-second grace period the parent escalates to `SIGKILL`.

### Why this works

- **GIL is irrelevant.** SIGTERM is delivered by the kernel; the Python code
  doesn't have to opt in or check anything.
- **No orphans.** Process-group kill catches every descendant the worker
  spawned. We never have to track ffmpeg PIDs separately.
- **No half-written transcripts.** `transcript.json` is the *last* thing
  the worker writes, after filtering. If the worker dies before that, the
  output directory has at most an `audio.16khz.wav` file (no transcript),
  which is unambiguously a failed/partial state.

### IPC

- **Progress** flows worker → parent over a `multiprocessing.Queue`.
- **Final result** (success object OR pickled exception) flows over a
  separate `Queue`. Using two queues so a flood of progress updates can't
  starve the result delivery.
- A `_DONE` sentinel on the progress queue signals "worker is shutting down,
  no more updates coming."

### Cancellation contract

- `asyncio.Event` set by the caller is the public cancel signal.
- The parent coroutine polls the event between every progress drain (every
  ~250ms). On set:
  1. Send `SIGTERM` to the process group.
  2. Wait up to 5s for the worker to die.
  3. Send `SIGKILL` if it hasn't.
- Raises `TranscriptionCancelled` to the caller.

### Public state machine (HTTP / Job layer, F1 Phase 2)

The cancellation contract above is the *internal* mechanic. The HTTP layer
exposes a slightly richer state machine so callers can distinguish "DELETE
acknowledged but worker still being killed" from "fully reaped":

```
queued ──► running ──► completed                  (happy)
                   ╲─► failed                     (error)
                   ╲─► cancelling ──► cancelled   (DELETE)
```

- `DELETE /jobs/{id}` flips `status` from `running` → `cancelling`
  synchronously and returns `{"status":"cancelling"}` immediately.
- The `_run_transcription` background task, when its
  `TranscriptionCancelled` handler runs (after SIGTERM/SIGKILL has
  reaped the worker and the parent has cleaned up `audio.16khz.wav`),
  transitions `cancelling` → `cancelled`. That's a terminal state.
- Clients poll `GET /jobs/{id}` to observe the transition. Treat
  `cancelling` as non-terminal — the worker may still be holding the
  audio file or the output dir.
- A second `DELETE` on a `cancelling` job is idempotent — returns
  `{"status":"cancelling","message":"already cancelling"}`.

## Consequences

**Positive**

- Survives every cancellation mode the F1 prompt cares about (user clicks
  cancel, app crashes, parent dies). Process groups die with their parent
  when the parent dies hard.
- No bespoke thread-cooperation machinery in WhisperX or ffmpeg code —
  works because of how POSIX schedules signals, not because we wrote
  cleanup hooks.
- One worker process per concurrent job — natural concurrency boundary if
  we ever want to run two transcriptions in parallel.

**Negative**

- Each worker carries the cost of loading WhisperX models from scratch
  (~5s per spawn). For F1's interactive use this is hidden behind the
  audio-extraction progress; for batch use later we'd want a long-running
  worker pool. Out of scope for v1.
- `spawn` + multiprocessing has CLI/PyInstaller gotchas on macOS — the
  child re-imports modules, which means import-time side effects in
  `app/__init__.py` would run twice. We keep `app/__init__.py` empty so
  this is a non-issue, but it's a constraint to remember.
- Windows has no `os.setsid` / process groups in the POSIX sense. On
  Windows we'll use `CREATE_NEW_PROCESS_GROUP` + `TerminateProcess`, and
  the worker's child processes will be killed via a Win32 Job Object.
  Windows port is out of scope until packaging milestone — ADR will be
  amended then.

## Alternatives considered

- **`asyncio.Event` polled inside the worker.** Doesn't work for the
  WhisperX call itself (synchronous C-extension call doesn't yield).
- **Threads + `Thread._stop()` / `ctypes.PyThreadState_SetAsyncExc`.**
  Asynchronous exception injection works for pure-Python threads but is
  unreliable across C extensions and explicitly discouraged in CPython
  docs. Rejected.
- **`concurrent.futures.ProcessPoolExecutor`.** Doesn't expose
  per-future cancellation of in-flight tasks; you can shut the whole
  pool down but not individual jobs. Not a fit for the F1 cancellation
  story.
- **Track ffmpeg PIDs manually.** Means the worker has to register and
  deregister every subprocess it spawns, and a crash mid-spawn leaks.
  Process groups give us that bookkeeping for free.

## Verification

Manual test from the CLI:

```bash
# Normal run — should complete and write transcript.json
python -m sidecar.cli.transcribe_cli samples/test-1.mp4 --output /tmp/test-1-project

# Cancel after 5 seconds — should exit 130 with no orphaned processes
python -m sidecar.cli.transcribe_cli samples/test-1.mp4 --output /tmp/test-1-project \
    --simulate-cancel-after 5

# After cancel, this should print nothing:
pgrep -fl "app.main|transcribe_cli|ffmpeg.*test-1"
```

Captured in Phase 1 of F1.

# Architecture

TextBased is three loosely coupled layers running on the user's machine.

```
┌──────────────────────────────────────────────────────┐
│                  Tauri 2 shell (Rust)                │
│  - Window, native file dialogs, reveal-in-Finder     │
│  - Reserves a free TCP port at launch                │
│  - Spawns the Python sidecar with --port NNNN        │
│  - Exposes get_sidecar_port to the WebView           │
└──────────────────────────────────────────────────────┘
               ↕ Tauri IPC (one command)
┌──────────────────────────────────────────────────────┐
│              Angular 18 UI (WebView)                 │
│  - Transcript editor, video preview, captions panel, │
│    filler review, export dialog                      │
│  - State in signals; no state library                │
│  - Talks to the sidecar over HTTP on that port       │
└──────────────────────────────────────────────────────┘
               ↕ HTTP (127.0.0.1:NNNN)
┌──────────────────────────────────────────────────────┐
│           Python 3.11 sidecar (FastAPI)              │
│  /health, /projects/…, /jobs/…                       │
└──────────────────────────────────────────────────────┘
               ↕ subprocess / library calls
┌──────────────────────────────────────────────────────┐
│        WhisperX (in a worker process) │ FFmpeg       │
└──────────────────────────────────────────────────────┘
```

## Why three layers

- **Tauri** is the only piece that touches the OS shell. Rust gives a small binary with a tight permission model (see [`decisions/0006-fs-capability-scope.md`](decisions/0006-fs-capability-scope.md)).
- **Angular** is the editor. Standalone components and signals avoid NgModules and a separate state library. Plain CSS with tokens (see [`../design/tokens.css`](../design/tokens.css)) keeps the build simple.
- **The Python sidecar** is where the speech model lives. WhisperX and PyTorch are Python-native; calling them from Rust would be a perpetual maintenance tax. Running them in a child process means the sidecar can be developed and tested without a window, and heavy work never blocks the UI.

## Cross-process contracts

- **Port handshake.** Tauri picks a free TCP port and passes it to the sidecar via `--port`. The same port reaches Angular through the `get_sidecar_port` command. See [`decisions/0003-port-handshake.md`](decisions/0003-port-handshake.md).
- **Sidecar lifecycle.** `tauri-plugin-shell` spawns the sidecar and pipes its output into the app log; the shell kills it on exit, and the sidecar also exits by itself if its parent disappears. See [`decisions/0002-tauri-2x-sidecar.md`](decisions/0002-tauri-2x-sidecar.md) and [`decisions/0004-sidecar-lifecycle.md`](decisions/0004-sidecar-lifecycle.md).
- **Who may call the sidecar.** It binds `127.0.0.1` only, and rejects any request whose `Origin` is not the app's own UI or whose `Host` is not loopback, so a web page open in the user's browser cannot drive it. The Angular dev server's origin is accepted only when the sidecar is started with `--dev`, which the source-checkout wrapper does. The guard lives in `sidecar/app/main.py`.
- **Child processes die with the sidecar.** The transcription worker watches its parent; FFmpeg jobs are registered with a small helper (`sidecar/app/services/reaper.py`) that kills them and removes partial output if the sidecar goes away, however it goes.
- **Long-running jobs.** Transcription, noise reduction and export each return a `job_id` immediately. The UI polls `GET /jobs/{job_id}` for progress and message; `DELETE /jobs/{job_id}` cancels. Transcription runs in a separate worker process so cancelling can kill it outright. See [`decisions/0007-process-cancellation-model.md`](decisions/0007-process-cancellation-model.md).

## HTTP surface

| Route | Purpose |
|---|---|
| `GET /health` | Liveness |
| `POST /projects`, `GET /projects/recent`, `GET /projects/{id}` | Create, list recent, load |
| `GET /projects/{id}/thumbnail` | Poster frame for the recent list |
| `PUT /projects/{id}/edits` | Save cuts and text overrides |
| `POST /projects/{id}/fillers/detect`, `PUT /projects/{id}/fillers` | Detect verbal tics, save accept/reject decisions |
| `PUT /projects/{id}/audio` | Choose original or cleaned audio |
| `GET/PUT /projects/{id}/captions`, `…/captions/regenerate`, `…/captions/style`, `…/captions/burn-in` | Caption segments, style, burn-in vs SRT |
| `GET/PUT /projects/{id}/chapters` | Chapter markers |
| `POST /jobs/transcribe`, `POST /jobs/audio-enhance`, `POST /jobs/export` | Start a job |
| `GET /jobs/{job_id}`, `DELETE /jobs/{job_id}` | Poll, cancel |

Run the sidecar standalone (see [`setup.md`](setup.md)) and open `/docs` for the generated OpenAPI reference.

## CLI before UI

Every backend capability ships first as a Python CLI script under [`../sidecar/cli/`](../sidecar/cli/) that can be run from a terminal against a real video. Only after the CLI behaves correctly does it get wrapped in a FastAPI route and exposed to the UI. This keeps the surface small and makes regressions reproducible without launching the app.

## Project file format

A project is a `.ccproj` directory under `~/TextBased/Projects`. (The extension is a leftover from the working name CleanCut; see [`decisions/0013-rename-textbased.md`](decisions/0013-rename-textbased.md).)

```
<name>.ccproj/
├── manifest.json     project id, absolute path of the source video, language, timestamps
├── transcript.json   words with start/end times and confidence (written by transcription)
├── edits.json        cuts and text overrides (the user's edits)
├── fillers.json      detected verbal tics and accept/reject state
├── audio.json        whether the cleaned audio is in use
├── enhanced.wav      cleaned audio, when noise reduction has been run
├── captions.json     caption style, segments, burn-in flag
├── chapters.json     chapter markers
└── thumbnails/       poster frame for the recent-projects list
```

`transcript.json` and `edits.json` are the system of record. The source video is referenced by path and never copied or modified; if it moves, the project reports it as missing. The recent-projects index lives in the app-support directory (`~/Library/Application Support/TextBased/recent.json` on macOS).

## What is deliberately not here

- No cloud component, no account, no telemetry. The only network access is a one-time download of the speech models: the Whisper model (from Hugging Face) and the English alignment model (from PyTorch's model host) on first transcription, and a Hindi alignment model (from Hugging Face) the first time you transcribe Hindi. The voice-activity model ships inside WhisperX.
- No background daemon and no shared state across app instances.
- No plugin system.
- No installer pipeline yet: the app is built and run from source. Signed installers, auto-update and the Windows build are deferred, see [`decisions/0012-deferred-and-research.md`](decisions/0012-deferred-and-research.md).

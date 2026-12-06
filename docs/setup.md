# Local development setup

Supported today: macOS 13 or newer on Apple Silicon. Windows 10/11 x64 is planned and the notes below are kept for whoever picks it up, but nobody has built or run the app there yet. Linux is not a target for users; the sidecar test suite runs on it in CI.

## Required tools (versions are pinned for a reason — do not bump without an ADR)

| Tool | Version | Why |
|---|---|---|
| Node.js | 20 LTS or newer | Angular 18 requires Node ≥ 18.13; we standardize on 20 LTS. |
| Python | **3.11.9** | WhisperX is sensitive to Python minor versions. PyTorch 2.x has known issues on 3.12. Do not use 3.12+. |
| Rust (cargo + rustc) | 1.77.2+ | Minimum for the Tauri 2 plugins in use (`rust-version` in `src-tauri/Cargo.toml`). |
| FFmpeg (system) | 6.x or newer, built with libx264 | Must be on your `PATH`: the app calls `ffmpeg` and `ffprobe` for audio extraction, noise reduction and export. Homebrew's build works. |

## Installing on macOS (Apple Silicon)

### Rust

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
# accept defaults; this installs ~/.cargo/bin/cargo and rustc
source "$HOME/.cargo/env"
cargo --version   # expect: cargo 1.77.2 or newer
```

### Tauri CLI

The `cargo tauri` subcommand is provided by the `tauri-cli` crate, which has to
be installed once (it isn't bundled with rustup):

```bash
cargo install tauri-cli@^2 --locked
cargo tauri --version   # expect: tauri-cli 2.x
```

This compiles tauri-cli from source (~2-3 min on Apple Silicon). It's a
one-time cost; the binary lands at `~/.cargo/bin/cargo-tauri`.

### Python 3.11.9 via pyenv

The system Python on macOS is whatever Apple ships; it is not 3.11. Use `pyenv` to get an isolated 3.11.9.

```bash
brew install pyenv
pyenv install 3.11.9
pyenv local 3.11.9    # run this from the repo root; creates .python-version
python --version       # expect: Python 3.11.9
```

If you prefer not to use pyenv, install [python.org's 3.11.9 installer](https://www.python.org/downloads/release/python-3119/) and ensure `python3.11` is on PATH.

### Node.js 20

```bash
brew install node@20
brew link --overwrite node@20
node --version    # expect: v20.x
```

### FFmpeg

```bash
brew install ffmpeg
ffmpeg -version   # expect: ffmpeg version 6.x or 7.x or 8.x
```

## Installing on Windows (x64, untested)

- **Rust** — install from [rustup.rs](https://rustup.rs/). Use the MSVC toolchain (default).
- **Python 3.11.9** — install from [python.org](https://www.python.org/downloads/release/python-3119/). Tick "Add Python to PATH" during install.
- **Node.js 20** — install from [nodejs.org](https://nodejs.org/). Pick the 20 LTS line.
- **FFmpeg** — install via [Scoop](https://scoop.sh/) (`scoop install ffmpeg`) or the Gyan.dev release builds.
- **Visual Studio Build Tools** — Tauri requires the C++ build tools and the Windows 10/11 SDK. Install via the Visual Studio Installer ("Desktop development with C++" workload).

## Sidecar (Python) setup

From the repo root:

```bash
cd sidecar
python -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt
```

### PyTorch install (platform-specific)

- **macOS Apple Silicon** — `pip install torch torchaudio` installs the build with MPS (Metal Performance Shaders) support by default in PyTorch 2.x. **However**, the WhisperX transcribe path uses `ctranslate2` which has no MPS support, and PyTorch MPS turned out to be ~30× slower than CPU for the alignment step in our tests. So even though MPS is "available", we run on CPU. Details in [`decisions/0005-whisperx-install.md`](decisions/0005-whisperx-install.md).
- **Windows with NVIDIA GPU** — install the CUDA build that matches your driver. See [pytorch.org's selector](https://pytorch.org/get-started/locally/) for the exact `pip install` command. WhisperX runs on CUDA cleanly there.
- **Windows without NVIDIA / Linux dev** — install the CPU build (`pip install torch --index-url https://download.pytorch.org/whl/cpu`).

The app runs transcription on the CPU today. Picking a GPU backend at runtime is not implemented.

### WhisperX install

WhisperX is the speech-to-text engine for F1 and downstream features. It's notoriously version-sensitive — the install order below is what worked on M-series Mac with Python 3.11.9. Don't deviate without re-verifying.

```bash
cd sidecar
source .venv/bin/activate                # Windows: .venv\Scripts\activate
pip install --upgrade pip                # 26.x or newer
pip install torch torchaudio             # PyTorch first — WhisperX pins it
pip install whisperx ffmpeg-python       # pulls ctranslate2, faster-whisper, pyannote.audio
```

Do **not** install pyannote.audio explicitly. It comes as a transitive dependency of WhisperX and is only used internally for voice activity detection (VAD). Speaker diarization is out of scope for v1, so we never call its diarization API.

After install, verify the full pipeline:

```bash
# from repo root, with sidecar/.venv activated
python sidecar/cli/verify_whisperx.py samples/test-clip.wav
```

First run downloads the Whisper medium model (about 1.4 GB, cached under `~/.cache/huggingface/`) and the English alignment model (about 360 MB, under `~/.cache/torch/`). Transcribing Hindi downloads a separate alignment model (about 1.2 GB) the first time. Expect ~25s on first run (mostly download), ~15s on subsequent runs for a 15s clip on M-series.

If `samples/test-clip.wav` doesn't exist, generate it:

```bash
say -v Samantha "Today I want to show you how to edit a video. Um, the first step is to import your footage." -o /tmp/clip.aiff
ffmpeg -i /tmp/clip.aiff -ac 1 -ar 16000 samples/test-clip.wav
```

### Frozen requirements

`sidecar/requirements.txt` pins exact versions of the entire dependency tree (~115 packages). Use it for reproducible installs:

```bash
pip install -r sidecar/requirements.txt
```

To regenerate after changing direct dependencies, see the comment block at the top of that file.

## UI (Angular) setup

From the repo root:

```bash
cd ui
npm install
npm start    # serves Angular at http://localhost:4200
```

## Tauri shell setup

From the repo root:

```bash
cd src-tauri
cargo build   # first build pulls a lot — expect 5–10 minutes
```

## Running the whole app locally

```bash
./scripts/dev.sh
```

This script checks that the tools above are installed, creates `sidecar/.venv` and installs the UI dependencies on first run, then hands over to `cargo tauri dev`, which:

1. Starts the Angular dev server on `localhost:4200`.
2. Reserves a free port and spawns the sidecar on it.
3. Opens the app window pointing at the Angular dev server.

### Running the sidecar standalone (no Tauri)

Useful for `curl`-testing the FastAPI routes. Run from the **repo root** (not from inside `sidecar/`) so the `sidecar` package is on `sys.path`:

```bash
sidecar/.venv/bin/python -m sidecar.app.main --port 8765
curl -sS http://127.0.0.1:8765/health
```

Add `--dev` if you want a browser tab on the Angular dev server (`http://localhost:4200/?port=8765`) to reach it. Without the flag the sidecar only answers the packaged app's own origin; `curl` works either way because it sends no `Origin` header.

The Tauri sidecar wrapper does the same thing — it `cd`s to the repo root and runs `python -m sidecar.app.main --dev`. Routes in `sidecar/app/routes/*` use absolute imports (`from sidecar.app.services...`), which only resolve when invoked this way.

## Smoke test

Drop a short MP4 onto the window. If a transcript appears, all three layers are wired up: the shell handed the file path to the UI, the UI reached the sidecar, and the sidecar ran WhisperX.

## Running the test suite

The sidecar has a pytest suite under `sidecar/tests/`. Test-only dependencies live in `sidecar/requirements-dev.txt`, separate from what the app needs to run.

```bash
sidecar/.venv/bin/pip install -r sidecar/requirements-dev.txt
sidecar/.venv/bin/python -m pytest -c sidecar/pytest.ini
```

The suite takes about half a minute. It covers the pure logic (cut arithmetic, filler detection, captions, chapters, export planning) and the HTTP routes (validation, the job state machine, the `.ccproj` format, the recent-projects index). WhisperX itself is mocked in route tests; for real transcription run `sidecar/cli/verify_whisperx.py` against `samples/test-clip.wav`. Tests that need a video file use `samples/test-1.mp4` when it exists and otherwise generate a two-second clip with ffmpeg, so the whole suite runs in a fresh clone and in CI.

The UI is covered end to end by Playwright rather than by component unit tests:

```bash
cd ui && npx playwright install chromium   # once
cd ui && npx playwright test
```

The Playwright suite needs one real clip at `samples/test-1.mp4` (any short talking-head MP4; see [`../samples/README.md`](../samples/README.md)). It is not in the repo, so CI does not run this suite.

## Common gotchas

- **`python` resolves to 3.14 instead of 3.11** — `pyenv local 3.11.9` from the repo root fixes this for the project. Verify with `python --version`.
- **`cargo: command not found` after rustup install** — your shell needs `source "$HOME/.cargo/env"` or a new terminal.
- **Tauri build fails on macOS with "no such file or directory" for sidecar** — the per-target-triple wrapper script is missing. See [`decisions/0002-tauri-2x-sidecar.md`](decisions/0002-tauri-2x-sidecar.md) for the naming convention.

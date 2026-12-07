<p align="center">
  <img src="design/icon/textbased-icon-1024.png" alt="TextBased icon" width="112">
</p>

<h1 align="center">TextBased</h1>

<p align="center">
  <strong>Edit video by editing text.</strong><br>
  Delete words in the transcript and they are cut from the video.<br>
  Runs entirely on your own machine. Your footage never leaves it.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue" alt="License: GPL-3.0-or-later"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20Apple%20Silicon-lightgrey" alt="Platform: macOS Apple Silicon">
  <img src="https://img.shields.io/badge/status-pre--release-orange" alt="Status: pre-release">
  <a href="https://github.com/rebcoder/text-based/actions/workflows/ci.yml"><img src="https://github.com/rebcoder/text-based/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/images/editor-light.png">
    <img src="docs/images/editor.png" alt="The TextBased editor: transcript on the left with cut words struck through, video preview with live captions on the right" width="860">
  </picture>
</p>

TextBased is a desktop editor for talking-head video. It transcribes your recording, shows you the words, and lets you cut the video by deleting them. It also removes filler words, reduces background noise, adds captions and writes chapter markers. It is built for Indian creators first: alongside English verbal tics it looks for Hinglish ones like *matlab* and *yaar*, it has a Hindi mode, and after a one-time model download it works fully offline.

> **Status: pre-release.** Works end to end on macOS Apple Silicon. Windows x64 is planned but not yet built. There are no installers yet, so you build from source (about 15 minutes, [see below](#build-from-source)).

## Features

### Edit by transcript

Select words and press Delete: they are struck through in the transcript and skipped in the video. Arrow keys, Shift and Cmd+A work like a text editor, and everything can be undone. Find and replace fixes transcript typos without touching the audio.

<p align="center">
  <img src="docs/images/search.png" alt="Searching the transcript: five matches for a word highlighted, with the second one selected" width="760">
</p>

### Remove verbal tics

TextBased finds verbal tics such as *you know*, *I mean*, *actually*, *basically* and *literally*, plus a Hindi and Hinglish list (*matlab*, *yaar*, *toh*, *accha*) that has not yet been tested on real recordings. You review each one in context, accept or reject it, and remove the rest in one go.

<p align="center">
  <img src="docs/images/verbal-tics.png" alt="The verbal tics review dialog listing five detected tics (you know, I mean, actually, basically), each shown in its sentence with a checkbox" width="760">
</p>

### Captions and export

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/captions.png" alt="The captions panel: four caption styles, a burn-in toggle, and the list of caption lines with timestamps">
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/export.png" alt="The export dialog: resolution, aspect ratio and quality presets, destination folder, file name, and chapters">
    </td>
  </tr>
  <tr>
    <td valign="top">
      <strong>Captions.</strong> Four styles with a live preview on the video. Click a line to jump there, double-click to fix its text. Burn them into the video or export an <code>.srt</code> file. Burned-in captions are Latin script only for now; Hindi in Devanagari exports as SRT.
    </td>
    <td valign="top">
      <strong>Export.</strong> H.264/AAC MP4 at 720p, 1080p or 4K, in the original shape or cropped to 16:9, 9:16 or 1:1. 4K needs a source at least 1440p tall; it never upscales. Cuts are sample-accurate on audio and frame-accurate on video. Cancel any time; no partial files are left behind.
    </td>
  </tr>
</table>

### And also

- **Noise reduction.** One click, runs in the background with progress and a cancel button. A/B compare original and cleaned audio before you export.
- **Chapter markers.** YouTube-ready chapters generated from natural pauses in the kept speech, one click to copy.
- **Language.** Auto-detect, English, or Hindi. Hindi support is implemented but not yet validated on real Hindi recordings, see [ADR 0011](docs/decisions/0011-v1.1-language-fillers-chapters.md).
- **Projects.** Recent projects reopen where you left them. The source video is referenced, never copied or modified.
- **Dark and light themes** that follow your system setting.

<p align="center">
  <img src="docs/images/home.png" alt="The start screen: a drop zone for a video, a spoken-language selector, and the recent projects list" width="760">
</p>

Screenshots show the synthetic sample project used by the test suite.

## Privacy

Everything runs locally: transcription, audio cleanup, export. Once the app is built, its only network access is a one-time download of the speech models on first use (about 1.8 GB, plus about 1.2 GB more the first time you transcribe Hindi). There is no account, no telemetry, no cloud processing.

## How it works

Three layers in one desktop app:

| Layer | Tech | Job |
|---|---|---|
| Shell | [Tauri 2](https://tauri.app) (Rust) | Native window, file dialogs, spawns and supervises the sidecar |
| UI | [Angular 18](https://angular.dev), standalone components, signals, plain CSS | Transcript editor, video preview, captions, export flow |
| Sidecar | Python 3.11 + [FastAPI](https://fastapi.tiangolo.com) on a random localhost port | [WhisperX](https://github.com/m-bain/whisperX) transcription with word timestamps, filler detection, FFmpeg noise reduction and export |

A project is a `.ccproj` folder holding the transcript, edits, fillers, captions and chapters as JSON. The source video is referenced, never copied. Read [docs/architecture.md](docs/architecture.md) for the full picture and [docs/decisions/](docs/decisions/) for why things are the way they are.

## Build from source

Requirements: macOS 13 or newer on Apple Silicon, Rust 1.77.2+, Node 20+, Python 3.11.9 (via pyenv), FFmpeg 6+ (with libx264) on your PATH, and about 5 GB of disk for Python dependencies and models.

```bash
git clone https://github.com/rebcoder/text-based.git
cd text-based
./scripts/dev.sh
```

The first run creates the Python virtualenv, installs dependencies and compiles the Rust shell. The first transcription downloads the models. Full instructions, version pins and platform notes are in [docs/setup.md](docs/setup.md).

Run the tests:

```bash
sidecar/.venv/bin/pip install -r sidecar/requirements-dev.txt   # once
sidecar/.venv/bin/python -m pytest -c sidecar/pytest.ini        # backend, ~380 tests
cd ui && npx playwright install chromium                        # once
cd ui && npx playwright test                                    # end-to-end UI, 31 tests
```

The backend suite needs no footage. The end-to-end suite needs one short talking-head clip saved as `samples/test-1.mp4` (see [samples/README.md](samples/README.md)); footage is never committed to this repository.

## Known limitations

- **macOS on Apple Silicon only.** Nothing has been built or run on Windows, Intel Macs or Linux yet.
- **No installer.** You build from source, and FFmpeg has to be installed separately.
- **Transcription runs on the CPU.** On an M-series Mac it measured at about real time on short clips, so expect a 10-minute video to take around 10 minutes.
- **Transcription is not tuned for Indian accents.** It uses the standard multilingual Whisper `medium` model, and its accuracy on Indian English has not been measured yet.
- **Videos up to 2 hours and 5 GB**, MP4 or MOV, one speaker.
- **Hindi and Hinglish are unvalidated.** The Hindi and Hinglish paths are implemented and tested on synthetic input, not yet on real recordings.
- **Burned-in captions are Latin script only.** Other scripts export as an SRT file instead.
- **Plain *um* and *uh* are not detected**, because the speech model leaves them out of the transcript ([ADR 0008](docs/decisions/0008-f3-scope-narrowing.md)). Word and phrase tics such as *actually* and *you know* are.
- **Noise reduction is a denoiser**, not a studio-voice generator ([ADR 0009](docs/decisions/0009-f4-engine-afftdn.md)).

## Roadmap

- Windows x64 build
- Signed installers and auto-update
- Measure transcription accuracy on real Indian English recordings
- Hindi and Hinglish validation on real recordings, and a Hindi-tuned speech model
- Second noise-reduction engine (DeepFilterNet) behind an A/B switch
- Reorder by cut and paste in the transcript

See [docs/decisions/0012-deferred-and-research.md](docs/decisions/0012-deferred-and-research.md) for what was deliberately deferred and why.

## Contributing

Bug reports and pull requests are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md) first: it covers the dev setup, the test gate, and the one rule that matters most here, that a feature is not done until it works on real footage.

## License

Copyright © 2026 rebcoder.

TextBased is free software, released under the [GNU General Public License, version 3 or later](LICENSE). You can use it, study it, change it and share it. If you distribute a modified version, it has to stay under the same license and come with its source. It comes with no warranty.

Third-party components and their licenses are listed in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## Acknowledgements

TextBased stands on [WhisperX](https://github.com/m-bain/whisperX), [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and [CTranslate2](https://github.com/OpenNMT/CTranslate2), [pyannote.audio](https://github.com/pyannote/pyannote-audio) for voice activity detection, [FFmpeg](https://ffmpeg.org), [Tauri](https://tauri.app) and [Angular](https://angular.dev). Fonts: [Fraunces](https://github.com/undercasetype/Fraunces), [Geist](https://vercel.com/font) and [JetBrains Mono](https://www.jetbrains.com/lp/mono/), all under the SIL Open Font License.

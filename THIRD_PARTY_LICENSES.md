# Third-party licenses

TextBased is licensed under GPL-3.0-or-later (see [LICENSE](LICENSE)). It
depends on the following components, all under licenses compatible with it.
Full license texts ship with each package; the runtime models are downloaded
by the user on first use and are not part of this repository.

## Python sidecar (runtime)

| Package | License |
|---|---|
| torch, torchaudio | BSD-3-Clause |
| whisperx | BSD-2-Clause |
| faster-whisper, ctranslate2 | MIT |
| pyannote.audio (voice activity detection only) | MIT; bundled WeSpeaker files Apache-2.0 |
| transformers, huggingface_hub, tokenizers, safetensors, lightning, torchmetrics, nltk | Apache-2.0 |
| onnxruntime, fastapi, pydantic, Pillow (MIT-CMU) | MIT |
| numpy, scipy, uvicorn, av | BSD |
| ffmpeg-python | Apache-2.0 |

## Python (development only, not shipped)

pytest (MIT), httpx (BSD-3-Clause), librosa (ISC), soundfile (BSD-3-Clause),
python-soxr (LGPL-2.1-or-later, dynamically linked).

## UI

Angular (MIT), @tauri-apps/api and plugins (Apache-2.0 OR MIT), rxjs
(Apache-2.0), tslib (0BSD), zone.js (MIT).

## Rust shell

tauri and tauri-plugin-* (Apache-2.0 OR MIT), serde, serde_json, log
(MIT OR Apache-2.0).

## Fonts

Fraunces, Geist, JetBrains Mono: SIL Open Font License 1.1. Copyright
holders and the full OFL text are in
[ui/public/fonts/LICENSES.md](ui/public/fonts/LICENSES.md).

## External tools

FFmpeg (LGPL-2.1-or-later, or GPL-2.0-or-later when built with libx264) is
called as a separate process and is not bundled in this repository. The
export path uses libx264, so a GPL build of FFmpeg is required; that is
compatible with this project's GPL-3.0-or-later license.

## Runtime models

OpenAI Whisper weights (MIT) and wav2vec2 alignment models (license varies
by language model, mostly Apache-2.0 or MIT; check the model card of the one
used for your language). The pyannote voice-activity model (MIT) ships inside
the WhisperX package. No Hugging Face account or token is needed.

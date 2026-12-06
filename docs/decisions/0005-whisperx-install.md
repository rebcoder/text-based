# ADR 0005: WhisperX install — versions, devices, and what didn't work

**Status:** Accepted
**Date:** 2026-05-08

## Context

TextBased's transcription engine is WhisperX (PRD §6.1, §F1). The PRD calls
WhisperX out as the trickiest install in the stack and warns we'll spend
real time getting it to work. M0.5 was the milestone to verify the install
in isolation, away from feature-development pressure, and pin the working
combination so a fresh clone reproduces it.

This ADR captures the working stack on the owner's M-series Mac, the
non-obvious config decisions, and the dead ends so future-us doesn't
re-litigate them.

## Verified working stack

Python **3.11.9** (pinned via repo-root `.python-version`), on Apple Silicon
(`aarch64-apple-darwin`):

| Package | Version | Why this version |
|---|---|---|
| `torch` | 2.8.0 | WhisperX 3.8.5 pins `torch>=2.0,<2.9`. We installed 2.11.0 first; whisperx downgraded it transparently. |
| `torchaudio` | 2.8.0 | Must match torch minor. |
| `whisperx` | 3.8.5 | Latest as of 2026-05. Major API stable since 3.0. |
| `faster-whisper` | 1.2.1 | Pulled by whisperx; provides ctranslate2-backed inference. |
| `ctranslate2` | 4.7.1 | Pulled by faster-whisper; CPU-only on Apple Silicon. |
| `pyannote-audio` | 4.0.4 | Pulled by whisperx for VAD. **Not used for diarization.** |
| `transformers` | 4.57.6 | Used by whisperx alignment to load wav2vec2. |
| `numpy` | 2.4.4 | Numpy 2.x — verified compatible with the rest of the stack. |
| `ffmpeg-python` | 0.2.0 | Thin wrapper over the system `ffmpeg` binary (currently 8.1). |

Full pin list lives in [`sidecar/requirements.txt`](../../sidecar/requirements.txt) (~115 transitive packages).

## Install order (what works)

```bash
cd sidecar && source .venv/bin/activate
pip install --upgrade pip
pip install torch torchaudio          # 1. PyTorch first
pip install whisperx ffmpeg-python    # 2. WhisperX pulls everything else
```

Steps 1 and 2 must be in this order. Installing whisperx first works in
practice (it would pull torch as a transitive dep) but produces uglier
resolution traces and is slower on first run. PyTorch first lets pip cache
the heaviest wheel.

## Device selection — why we use CPU for both transcribe and align on Apple Silicon

The naive expectation was: M-series has a GPU, MPS is available, use it.
What actually happened:

### Step 1: transcribe (faster-whisper / ctranslate2)

- **`device="mps"` raises `ValueError: unsupported device mps`.** ctranslate2
  has CPU and CUDA backends only — no MPS support. There is no plan to add
  it (https://github.com/OpenNMT/CTranslate2 issue tracker has long-running
  requests).
- **`device="cpu"` with `compute_type="int8"`** is what we use. int8
  quantization gives ~3× speedup over float32 with negligible accuracy loss
  for ASR. Measured **9.2s for a 14.9s clip** (0.6× realtime — fine).

### Step 2: alignment (PyTorch wav2vec2)

- **`device="mps"` "works" but is unusably slow.** The wav2vec2 model from
  HuggingFace runs through PyTorch, which technically supports MPS. In
  practice, alignment on MPS took **401.7 seconds for a 14.9s clip** — 27×
  slower than realtime. Likely cause: many wav2vec2 ops have no MPS kernels
  and silently fall back to CPU per-op, paying the GPU↔CPU copy tax on each
  fallback.
- **`device="cpu"`** completed alignment in **0.9 seconds** for the same
  clip. ~450× faster than MPS.

Net result: both steps run on CPU. **Total wall time: 15.1s for 14.9s
audio = 1.0× realtime.** This meets the M0.5 acceptance criterion (under
30s for a 10s clip).

When we eventually package for Windows + NVIDIA, both steps move to CUDA.
We will not re-attempt MPS unless WhisperX or wav2vec2 ships fixes.

## What we tried that didn't work

| Attempt | Result | Why we abandoned it |
|---|---|---|
| `compute_type="float16"` on CPU | ctranslate2 falls back to float32 silently with a warning | int8 is the right choice on CPU; float16 buys nothing |
| MPS for transcribe | `ValueError: unsupported device mps` | Hard limitation of ctranslate2 |
| MPS for align | Worked but 27× slower than realtime | Per-op CPU fallback in wav2vec2 layers |
| `torchaudio.info(path)` for duration | `Couldn't find appropriate backend to handle uri` | torchaudio's bundled audio backends are flaky on Apple Silicon. We compute duration as `len(audio)/16000` from the numpy array WhisperX already loads. |
| Skipping `pyannote-audio` install | Not possible | WhisperX 3.x has it as a hard dependency for VAD |
| `pip install whisperx` before torch | Worked but slower resolution | Cosmetic — order didn't change end result |

## Diarization is explicitly off

The PRD excludes speaker diarization for v1 (single-speaker creator content).
Even though `pyannote-audio` is installed transitively, **we never call
`whisperx.DiarizationPipeline` or `whisperx.assign_word_speakers`**. This
keeps things simple: no Hugging Face access tokens, no pyannote model
downloads beyond the small VAD model that whisperx uses internally.

## Disk / network footprint

First-run downloads (cached at `~/.cache/huggingface/`):

| Asset | Size | When |
|---|---|---|
| Whisper medium model | ~770 MB | First call to `whisperx.load_model("medium")` |
| wav2vec2 align model (English) | ~360 MB | First call to `whisperx.load_align_model(language_code="en", ...)` |
| pyannote VAD model | ~17 MB | First inference call |

Total: ~1.1 GB cached after first run. Per-language alignment models will
download on demand if we transcribe non-English content.

## MPS re-evaluation cadence

**Status as of 2026-05-08: MPS is not a viable acceleration path for WhisperX 3.x.**

This is worth re-checking periodically because the upstream picture changes:

- **ctranslate2** could add an MPS backend. As of 2026-05-08 there's no
  open PR for it, but the maintainers have been receptive in the issue
  tracker.
- **PyTorch MPS** is improving each release. The wav2vec2 op-coverage gaps
  that caused our 27× slowdown could close.
- **WhisperX** could switch backends or add an alternative ASR path that
  doesn't go through ctranslate2.

**Action:** re-run `python sidecar/cli/verify_whisperx.py samples/test-clip.wav --device mps` quarterly (next check: **2026-08-08**) and compare to the CPU baseline. If MPS becomes 2× faster than CPU on either step, update this ADR and `pick_devices()` in the verify script.

## Forward-looking notes

- **Numpy 2.x compatibility was a real risk** but the entire stack worked on
  numpy 2.4.4. If a future package update breaks this, downgrading to
  numpy<2 is a known-safe escape hatch.
- **Lightning v1.5.4 → v2.6.1 checkpoint upgrade warning** appears on every
  load. Cosmetic; not a problem. Could be silenced with `python -m
  lightning.pytorch.utilities.upgrade_checkpoint` once if it becomes
  annoying.
- **`torchcodec` complains about FFmpeg version 8** (we have system FFmpeg
  8.1). Cosmetic warning during pyannote import. Doesn't affect anything
  because WhisperX uses `ffmpeg-python` (which shells out to system
  `ffmpeg`) for audio decoding, not torchcodec.
- **ctranslate2 has no Windows ARM64 wheel** at this time. Not a problem for
  our targets (Mac arm64 + Win x64 only).

## Verification commands

If WhisperX ever appears broken, run in this order to localize the failure:

```bash
# 1. PyTorch + MPS sanity
sidecar/.venv/bin/python -c "import torch; print(torch.__version__, torch.backends.mps.is_available())"

# 2. WhisperX import
sidecar/.venv/bin/python -c "import whisperx; print('ok')"

# 3. End-to-end on the 15s test clip
sidecar/.venv/bin/python sidecar/cli/verify_whisperx.py samples/test-clip.wav

# 4. End-to-end with explicit CPU (rules out device-pick logic)
sidecar/.venv/bin/python sidecar/cli/verify_whisperx.py samples/test-clip.wav --device cpu
```

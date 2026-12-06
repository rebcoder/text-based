"""M0.5 verification script: WhisperX word-level transcription.

Usage (from repo root, venv activated):
    python sidecar/cli/verify_whisperx.py samples/test-clip.wav
    python sidecar/cli/verify_whisperx.py samples/test-clip.wav --model large-v2
    python sidecar/cli/verify_whisperx.py samples/test-clip.wav --device cpu

This script is throwaway verification infrastructure. When F1 is implemented,
the real transcription logic will live in sidecar/services/transcribe.py and
expose a proper job-based API via FastAPI. The output JSON schema produced here
is the same one F1 will use, so this doubles as a schema fixture.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("verify_whisperx")


def pick_devices() -> tuple[str, str]:
    """Return (transcribe_device, align_device).

    On Apple Silicon both steps run on CPU because:
      - ctranslate2 (faster-whisper backend) has no MPS support — `mps` raises
        ValueError. CPU with int8 quantization is what we use instead.
      - The alignment step is wav2vec2 via PyTorch, which technically supports
        MPS, but in practice MPS alignment is ~30x SLOWER than CPU on M-series
        (likely missing kernels falling back to CPU per-op with overhead).
        Measured 401s for a 15s clip on MPS vs 5s on CPU. Documented in
        docs/decisions/0005-whisperx-install.md.

    On CUDA hardware (Linux/Windows + NVIDIA) both run on CUDA. We will revisit
    when packaging for Windows in month 5.
    """
    transcribe_device = "cpu"
    align_device = "cpu"
    try:
        import torch

        if torch.cuda.is_available():
            transcribe_device = "cuda"
            align_device = "cuda"
            logger.info("CUDA available — using cuda for both steps")
        elif torch.backends.mps.is_available() and torch.backends.mps.is_built():
            logger.info(
                "MPS available but unused: ctranslate2 doesn't support it for transcribe, "
                "and PyTorch MPS alignment is ~30x slower than CPU. Using cpu for both."
            )
        else:
            logger.info("no GPU acceleration — using cpu for both steps")
    except Exception as e:  # noqa: BLE001
        logger.warning("could not import torch: %s — defaulting to cpu", e)
    return transcribe_device, align_device


def transcribe(audio_path: Path, model_name: str, transcribe_device: str, align_device: str) -> dict:
    import whisperx  # import here so --help works without the full stack

    # int8 on CPU is ~3x faster than float32 with negligible quality loss for
    # speech recognition. ctranslate2 quantizes on the fly. Documented in
    # docs/decisions/0005-whisperx-install.md.
    compute_type = "int8" if transcribe_device == "cpu" else "float16"

    logger.info("loading model '%s' on device='%s' compute_type='%s'", model_name, transcribe_device, compute_type)
    t0 = time.perf_counter()
    model = whisperx.load_model(model_name, device=transcribe_device, compute_type=compute_type)
    logger.info("model loaded in %.1fs", time.perf_counter() - t0)

    logger.info("transcribing %s ...", audio_path)
    t1 = time.perf_counter()
    audio = whisperx.load_audio(str(audio_path))
    result = model.transcribe(audio, batch_size=8)
    logger.info("transcription done in %.1fs (detected language: %s)", time.perf_counter() - t1, result.get("language"))

    logger.info("aligning word-level timestamps on device='%s' ...", align_device)
    t2 = time.perf_counter()
    try:
        align_model, align_metadata = whisperx.load_align_model(
            language_code=result["language"],
            device=align_device,
        )
        aligned = whisperx.align(
            result["segments"],
            align_model,
            align_metadata,
            audio,
            device=align_device,
            return_char_alignments=False,
        )
    except Exception as e:  # noqa: BLE001
        if align_device != "cpu":
            logger.warning("alignment on %s failed (%s) — retrying on cpu", align_device, e)
            align_model, align_metadata = whisperx.load_align_model(
                language_code=result["language"], device="cpu"
            )
            aligned = whisperx.align(
                result["segments"],
                align_model,
                align_metadata,
                audio,
                device="cpu",
                return_char_alignments=False,
            )
        else:
            raise
    logger.info("alignment done in %.1fs", time.perf_counter() - t2)

    # Flatten segments → word list matching F1's schema
    words: list[dict] = []
    for seg in aligned["segments"]:
        for w in seg.get("words", []):
            words.append({
                "text": w.get("word", "").strip(),
                "start": round(w.get("start", 0.0), 3),
                "end": round(w.get("end", 0.0), 3),
                "confidence": round(w.get("score", 0.0), 4),
            })

    # WhisperX always loads audio at 16kHz mono — this is hardcoded in
    # whisperx.audio.SAMPLE_RATE (which we're depending on by inference, not
    # by importing it, because it's a private-ish module attr). If WhisperX
    # ever changes its internal sample rate, this duration calculation will
    # silently scale wrong. If you upgrade whisperx and durations look off
    # by a constant factor, suspect this assumption first.
    # We avoid torchaudio.info() because the bundled audio backends fail to
    # resolve on Apple Silicon — see ADR 0005.
    SAMPLE_RATE_HZ = 16000
    duration = len(audio) / SAMPLE_RATE_HZ

    return {
        "language": result.get("language", "unknown"),
        "duration_seconds": round(duration, 3),
        "words": words,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WhisperX word-level transcription verify")
    parser.add_argument("audio", type=Path, help="path to WAV/MP3/MP4 audio file")
    parser.add_argument("--model", default="medium", help="Whisper model name (default: medium)")
    parser.add_argument(
        "--device",
        default=None,
        help="device override applied to BOTH transcribe and align (cpu|mps|cuda). "
        "Default: auto (cpu for transcribe, mps for align on Apple Silicon).",
    )
    args = parser.parse_args(argv)

    if not args.audio.exists():
        print(f"error: audio file not found: {args.audio}", file=sys.stderr)
        return 1

    if args.device:
        transcribe_device = align_device = args.device
    else:
        transcribe_device, align_device = pick_devices()
    t_total = time.perf_counter()

    try:
        result = transcribe(args.audio, args.model, transcribe_device, align_device)
    except Exception as e:  # noqa: BLE001
        logger.error("transcription failed: %s", e, exc_info=True)
        return 1

    elapsed = time.perf_counter() - t_total
    logger.info("total wall time: %.1fs for %.1fs of audio (%.1fx realtime)", elapsed, result["duration_seconds"], result["duration_seconds"] / elapsed)

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

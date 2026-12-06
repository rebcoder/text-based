"""Objective audio-quality eval via DNSMOS (no-reference perceptual MOS).

Turns the F4 "does noise reduction actually help?" ears-question into numbers.
Three modes:

  # score one clip
  python -m sidecar.cli.audio_eval score enhanced.wav

  # before/after an enhancement (F4 regression signal)
  python -m sidecar.cli.audio_eval compare original.wav enhanced.wav

  # A/B two engines on the same source (afftdn vs DeepFilterNet — ADR 0012)
  python -m sidecar.cli.audio_eval ab --source clip.mp4 \
      --a afftdn.wav --b deepfilternet.wav

`compare`/`ab` extract audio from a video source automatically if given one.
DNSMOS runs at 16 kHz on CPU (~5s per 60s clip); the ONNX model is fetched
once by torchmetrics and cached. Remember DNSMOS predicts human MOS — it's an
objective tie-breaker and regression guard, not a replacement for a real
listen (see services/audio_quality.py).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from sidecar.app.services.audio_quality import (
    AudioQualityUnavailable,
    DnsmosScore,
    compare,
    dnsmos_score,
)


def _extract_audio_if_video(path: Path, tmp: Path) -> Path:
    """If `path` is a video/mixed container, pull a 48 kHz mono WAV; WAVs
    pass through untouched."""
    if path.suffix.lower() == ".wav":
        return path
    out = tmp / (path.stem + ".wav")
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(path),
         "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(out)],
        check=True,
    )
    return out


def _print_score(label: str, s: DnsmosScore) -> None:
    print(f"{label:22} SIG {s.sig:.3f}  BAK {s.bak:.3f}  "
          f"OVRL {s.ovrl:.3f}  P808 {s.p808_mos:.3f}")


def _print_delta(original: DnsmosScore, enhanced: DnsmosScore) -> None:
    print(f"{'metric':10} {'original':>10} {'enhanced':>10} {'Δ':>9}")
    for name, o, e in [
        ("SIG", original.sig, enhanced.sig),
        ("BAK", original.bak, enhanced.bak),
        ("OVRL", original.ovrl, enhanced.ovrl),
        ("P808", original.p808_mos, enhanced.p808_mos),
    ]:
        print(f"{name:10} {o:>10.3f} {e:>10.3f} {e - o:>+9.3f}")
    print("\nBAK↑ = less audible noise · SIG≈ = speech preserved · OVRL↑ = better overall")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="textbased-audio-eval",
                                     description="DNSMOS audio-quality eval.")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_score = sub.add_parser("score", help="score one clip")
    p_score.add_argument("audio", type=Path)

    p_cmp = sub.add_parser("compare", help="before/after an enhancement")
    p_cmp.add_argument("original", type=Path)
    p_cmp.add_argument("enhanced", type=Path)

    p_ab = sub.add_parser("ab", help="A/B two engines against one source")
    p_ab.add_argument("--source", type=Path, required=True)
    p_ab.add_argument("--a", type=Path, required=True, help="engine A output wav")
    p_ab.add_argument("--b", type=Path, required=True, help="engine B output wav")

    args = parser.parse_args(argv)

    try:
        with tempfile.TemporaryDirectory(prefix="textbased-audioeval-") as td:
            tmp = Path(td)
            if args.mode == "score":
                _print_score(args.audio.name, dnsmos_score(args.audio))

            elif args.mode == "compare":
                orig = _extract_audio_if_video(args.original, tmp)
                cmp = compare(orig, args.enhanced)
                _print_delta(cmp.original, cmp.enhanced)
                print("noise reduced:", "YES" if cmp.reduced_noise else "NO (BAK did not rise)")

            elif args.mode == "ab":
                src = _extract_audio_if_video(args.source, tmp)
                base = dnsmos_score(src)
                a = dnsmos_score(args.a)
                b = dnsmos_score(args.b)
                _print_score("source (original)", base)
                _print_score(f"A: {args.a.name}", a)
                _print_score(f"B: {args.b.name}", b)
                print("\nHigher BAK = quieter; higher SIG = clearer voice. "
                      "DNSMOS is a tie-breaker — confirm the winner by ear.")
    except AudioQualityUnavailable as e:
        sys.stderr.write(f"UNAVAILABLE: {e}\n")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

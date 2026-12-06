"""F4 CLI: reduce background noise on a video's audio from the terminal.

    python -m sidecar.cli.enhance_cli samples/test-2-casual.mp4 --output /tmp/enh

Prints machine-readable progress lines so a calling harness can grep them:

    PROGRESS: 0.42 Reducing background noise...

This wraps `sidecar.app.services.audio_enhance.enhance_audio()` directly —
no FastAPI layer. The CLI is the contract we validate against (and the
real-footage gate, per CONTRIBUTING.md) before exposing the same logic over HTTP.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from sidecar.app.services.audio_enhance import (
    DEFAULT_AFFTDN_FILTER,
    AudioEnhanceCancelled,
    AudioEnhanceRejected,
    enhance_audio,
    result_to_dict,
)

logger = logging.getLogger("textbased.cli.enhance")


def _emit_progress(progress: float, message: str) -> None:
    # One line, easy to grep, no log timestamps. Stdout is the contract.
    sys.stdout.write(f"PROGRESS: {progress:.3f} {message}\n")
    sys.stdout.flush()


async def _run(args: argparse.Namespace) -> int:
    cancel_token = asyncio.Event()
    if args.simulate_cancel_after is not None:
        async def _trip() -> None:
            await asyncio.sleep(args.simulate_cancel_after)
            sys.stdout.write(
                f"PROGRESS: -- requesting cancel "
                f"after {args.simulate_cancel_after}s\n"
            )
            sys.stdout.flush()
            cancel_token.set()
        asyncio.create_task(_trip())

    try:
        result = await enhance_audio(
            video_path=args.video,
            output_dir=args.output,
            progress_callback=_emit_progress,
            cancel_token=cancel_token,
            filter_spec=args.filter,
        )
    except AudioEnhanceRejected as e:
        sys.stderr.write(f"REJECTED: {e}\n")
        return 2
    except AudioEnhanceCancelled as e:
        sys.stderr.write(f"CANCELLED: {e}\n")
        return 130  # 128 + SIGINT, conventional for cancellation
    except Exception as e:  # noqa: BLE001 — final user-facing handler
        logger.exception("audio enhancement failed unexpectedly")
        sys.stderr.write(f"ERROR: {type(e).__name__}: {e}\n")
        return 1

    sys.stdout.write(f"RESULT: {json.dumps(result_to_dict(result))}\n")
    sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="textbased-enhance",
        description="Reduce background noise on a video's audio (F4 CLI).",
    )
    parser.add_argument(
        "video",
        type=Path,
        help="path to MP4 or MOV file (≤ 5GB, ≤ 2 hours)",
    )
    parser.add_argument(
        "--output", "-o",
        type=Path,
        required=True,
        help="directory to write enhanced.wav into (created if missing)",
    )
    parser.add_argument(
        "--filter",
        default=DEFAULT_AFFTDN_FILTER,
        help=(
            "ffmpeg audio filter string to apply. Dev convenience for A/B-ing "
            f"denoise settings; the shipped default is {DEFAULT_AFFTDN_FILTER!r} "
            "(see ADR 0009)."
        ),
    )
    parser.add_argument(
        "--simulate-cancel-after",
        type=float,
        default=None,
        metavar="SECONDS",
        help="for testing: trigger cancel_token after N seconds",
    )
    parser.add_argument(
        "--log-level",
        default="info",
        choices=["debug", "info", "warning", "error"],
        help="logging verbosity (default: info, goes to stderr)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())

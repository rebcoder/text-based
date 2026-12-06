"""F1 Phase 1 CLI: transcribe a video file end-to-end from the terminal.

    python -m sidecar.cli.transcribe_cli samples/test-1.mp4 --output /tmp/test-project

Prints machine-readable progress lines so a calling harness can grep them:

    PROGRESS: 0.42 Transcribing speech...

This wraps `sidecar.app.services.transcribe.transcribe()` directly. There is
no FastAPI layer involved — that's Phase 2. The CLI is the contract we test
against before exposing the same logic over HTTP.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from sidecar.app.services.transcribe import (
    TranscriptionCancelled,
    TranscriptionRejected,
    result_to_dict,
    transcribe,
)

logger = logging.getLogger("textbased.cli.transcribe")


def _emit_progress(progress: float, message: str) -> None:
    # One line, easy to grep, no log timestamps. Stdout is the contract.
    sys.stdout.write(f"PROGRESS: {progress:.3f} {message}\n")
    sys.stdout.flush()


async def _run(args: argparse.Namespace) -> int:
    cancel_token = asyncio.Event()
    if args.simulate_cancel_after is not None:
        # For testing trip-up #5: schedule a cancel from a sibling task.
        async def _trip() -> None:
            await asyncio.sleep(args.simulate_cancel_after)
            sys.stdout.write(
                f"PROGRESS: -- requesting cancel "
                f"after {args.simulate_cancel_after}s\n"
            )
            sys.stdout.flush()
            cancel_token.set()
        asyncio.create_task(_trip())

    # "auto" is the default; treat it as None so WhisperX auto-detects.
    forced_language = None if args.language == "auto" else args.language

    try:
        result = await transcribe(
            video_path=args.video,
            output_dir=args.output,
            progress_callback=_emit_progress,
            cancel_token=cancel_token,
            language=forced_language,
        )
    except TranscriptionRejected as e:
        sys.stderr.write(f"REJECTED: {e}\n")
        return 2
    except TranscriptionCancelled as e:
        sys.stderr.write(f"CANCELLED: {e}\n")
        return 130  # 128 + SIGINT, conventional for cancellation
    except Exception as e:  # noqa: BLE001 — final user-facing handler
        logger.exception("transcription failed unexpectedly")
        sys.stderr.write(f"ERROR: {type(e).__name__}: {e}\n")
        return 1

    # Success path: emit a compact summary as JSON to stdout.
    sys.stdout.write(f"RESULT: {json.dumps(result_to_dict(result))}\n")
    sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="textbased-transcribe",
        description="Transcribe a video file to word-level JSON (F1 CLI).",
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
        help="directory to write transcript.json into (created if missing)",
    )
    parser.add_argument(
        "--simulate-cancel-after",
        type=float,
        default=None,
        metavar="SECONDS",
        help="for testing: trigger cancel_token after N seconds",
    )
    parser.add_argument(
        "--language",
        default="auto",
        choices=["auto", "en", "hi"],
        help=(
            "force WhisperX to use this language code instead of "
            "auto-detecting. Dev convenience for testing only — the HTTP "
            "service does not expose this; F1.4 covers the user-facing "
            "override in a post-F2 milestone. (default: auto)"
        ),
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

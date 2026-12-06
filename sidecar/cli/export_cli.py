"""F6 CLI: export a project's final MP4 from the terminal.

    python -m sidecar.cli.export_cli /path/to/project.ccproj \
        --output /tmp/exported.mp4 --resolution 1080p --aspect 16:9 \
        --quality standard

Emits `PROGRESS: 0.42 Encoding...` lines like F1. `--write-srt` forces the SRT
sidecar; otherwise burn-in vs SRT is taken from the project's captions.json
`burn_in` (same as the HTTP route).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sidecar.app.services.export import (
    ExportCancelled,
    ExportOptions,
    ExportRejected,
    derive_write_srt,
    export_video,
    result_to_dict,
)


def _emit_progress(progress: float, message: str) -> None:
    sys.stdout.write(f"PROGRESS: {progress:.3f} {message}\n")
    sys.stdout.flush()


def _derive_write_srt(project: Path, forced: bool) -> bool:
    if forced:
        return True
    return derive_write_srt(project)


async def _run(args: argparse.Namespace) -> int:
    cancel_token = asyncio.Event()
    if args.simulate_cancel_after is not None:
        async def _trip() -> None:
            await asyncio.sleep(args.simulate_cancel_after)
            sys.stdout.write(f"PROGRESS: -- cancel after {args.simulate_cancel_after}s\n")
            sys.stdout.flush()
            cancel_token.set()
        asyncio.create_task(_trip())

    options = ExportOptions(
        resolution=args.resolution,
        aspect_ratio=args.aspect,
        quality=args.quality,
        write_srt=_derive_write_srt(args.project, args.write_srt),
    )
    try:
        result = await export_video(
            project_path=args.project,
            output_path=args.output,
            options=options,
            progress_callback=_emit_progress,
            cancel_token=cancel_token,
        )
    except ExportRejected as e:
        sys.stderr.write(f"REJECTED: {e}\n")
        return 2
    except ExportCancelled as e:
        sys.stderr.write(f"CANCELLED: {e}\n")
        return 130
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"ERROR: {type(e).__name__}: {e}\n")
        return 1

    sys.stdout.write(f"RESULT: {json.dumps(result_to_dict(result))}\n")
    sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="textbased-export",
        description="Export a project's final MP4 (F6 CLI).",
    )
    parser.add_argument("project", type=Path, help="path to a .ccproj directory")
    parser.add_argument("--output", "-o", type=Path, required=True, help="output .mp4 path")
    parser.add_argument("--resolution", default="1080p", choices=["720p", "1080p", "4k"])
    parser.add_argument("--aspect", default="original",
                        choices=["original", "16:9", "9:16", "1:1"])
    parser.add_argument("--quality", default="standard", choices=["web", "standard", "high"])
    parser.add_argument("--write-srt", action="store_true",
                        help="force SRT sidecar (else derived from captions.json burn_in)")
    parser.add_argument("--simulate-cancel-after", type=float, default=None, metavar="SECONDS")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())

"""F5 CLI: generate caption segments for a project and print them as a table.

    python -m sidecar.cli.captions_cli /path/to/project.ccproj --style default
    python -m sidecar.cli.captions_cli /path/to/project.ccproj --all

Reads `transcript.json` + `edits.json` (for cuts) directly from the .ccproj
directory — no FastAPI, no project index. Lets you eyeball the grouping logic
per style before any UI work (F5 Phase 1d).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sidecar.app.models.captions import STYLES, get_style
from sidecar.app.services.captions import (
    cut_ranges_from_edits,
    generate_segments,
)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text())


def _fmt_ts(ms: int) -> str:
    s, m = (ms / 1000) % 60, int(ms / 1000) // 60
    return f"{m:02d}:{s:06.3f}"


def _print_style(project_dir: Path, style_id: str, transcript: dict, cuts) -> None:
    style = get_style(style_id)
    segments = generate_segments(transcript, cuts, style)
    counts = [len(s.word_ids) for s in segments]
    spread = f"{min(counts)}-{max(counts)}" if counts else "-"
    print(f"\n=== style: {style.name} ({style.id}) — "
          f"{len(segments)} segments, {spread} words each ===")
    print(f"{'#':>3}  {'start':>10}  {'end':>10}  {'wIdx':>9}  text")
    print("-" * 78)
    for n, s in enumerate(segments, 1):
        wspan = f"{s.word_ids[0]}-{s.word_ids[-1]}"
        text = s.text
        if s.highlight_word_id is not None:
            # Mark the emphasized word with «...» so it's visible in the table.
            hi = s.highlight_word_id
            words = transcript["words"]
            target = (words[hi].get("text") or "").strip()
            text = text.replace(target, f"«{target}»", 1)
        print(f"{n:>3}  {_fmt_ts(s.start_ms):>10}  {_fmt_ts(s.end_ms):>10}  "
              f"{wspan:>9}  {text}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="textbased-captions",
        description="Generate + print caption segments for a .ccproj (F5 CLI).",
    )
    parser.add_argument("project", type=Path, help="path to a .ccproj directory")
    parser.add_argument(
        "--style", default="default", choices=list(STYLES.keys()),
        help="caption style preset (default: default)",
    )
    parser.add_argument(
        "--all", action="store_true",
        help="print all four styles (ignores --style)",
    )
    args = parser.parse_args(argv)

    proj: Path = args.project
    transcript_path = proj / "transcript.json"
    if not transcript_path.is_file():
        sys.stderr.write(
            f"ERROR: no transcript.json in {proj} — transcribe the project "
            "first (F1).\n"
        )
        return 2

    transcript = _load_json(transcript_path)
    edits_path = proj / "edits.json"
    edits = _load_json(edits_path) if edits_path.is_file() else {}
    cuts = cut_ranges_from_edits(edits)

    word_count = len(transcript.get("words") or [])
    print(f"project: {proj.name}")
    print(f"transcript: {word_count} words, {len(cuts)} cut range(s)")

    style_ids = list(STYLES.keys()) if args.all else [args.style]
    for sid in style_ids:
        _print_style(proj, sid, transcript, cuts)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""F3 Phase 1d — CLI wrapper around `detect_fillers`.

    python -m sidecar.cli.detect_fillers_cli /path/to/transcript.json

Emits a table to stdout for eyeballing detection quality. Pass --json to
get machine-readable output instead.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sidecar.app.services.filler_detect import detect_fillers, FillerMatch


def _format_clock(ms: int) -> str:
    total_sec = ms / 1000.0
    minutes = int(total_sec // 60)
    seconds = total_sec - minutes * 60
    return f"{minutes:02d}:{seconds:06.3f}"


def _context_snippet(words: list[dict], match: FillerMatch, window: int = 3) -> str:
    """Return `... w w w [match] w w w ...` for human eyeballing."""
    first = match.word_ids[0]
    last = match.word_ids[-1]
    before = words[max(0, first - window) : first]
    after = words[last + 1 : last + 1 + window]
    fmt = lambda ws: " ".join(w.get("text", "") for w in ws)
    matched = " ".join(words[i].get("text", "") for i in match.word_ids)
    return f"{fmt(before)} [{matched}] {fmt(after)}".strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="textbased-detect-fillers",
        description="Detect filler words in a transcript.json file (F3 Phase 1).",
    )
    parser.add_argument(
        "transcript",
        type=Path,
        help="path to transcript.json (M0.5 schema)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON instead of the human table",
    )
    parser.add_argument(
        "--context",
        action="store_true",
        help="(human table only) include a 3-word context snippet per match",
    )
    args = parser.parse_args(argv)

    if not args.transcript.is_file():
        print(f"error: transcript file not found: {args.transcript}", file=sys.stderr)
        return 1

    transcript = json.loads(args.transcript.read_text())
    matches = detect_fillers(transcript)
    words = transcript.get("words", [])

    if args.json:
        payload = {"matches": [m.to_dict() for m in matches]}
        print(json.dumps(payload, indent=2))
        return 0

    # Human-readable table.
    if not matches:
        print(f"0 fillers detected in {args.transcript.name} "
              f"({len(words)} words, {transcript.get('duration_seconds', 0):.1f}s).")
        return 0

    headers = ["TIMESTAMP", "WORD IDS", "PHRASE", "CONF"]
    if args.context:
        headers.append("CONTEXT")

    # Column widths.
    rows = []
    for m in matches:
        row = [
            _format_clock(m.start_ms),
            ",".join(str(i) for i in m.word_ids),
            m.phrase,
            f"{m.confidence:.2f}",
        ]
        if args.context:
            row.append(_context_snippet(words, m))
        rows.append(row)

    widths = [
        max(len(h), max((len(r[i]) for r in rows), default=0))
        for i, h in enumerate(headers)
    ]

    def fmt_row(cols: list[str]) -> str:
        return "  ".join(c.ljust(widths[i]) for i, c in enumerate(cols))

    print(fmt_row(headers))
    print(fmt_row(["-" * w for w in widths]))
    for row in rows:
        print(fmt_row(row))
    print(f"\nTotal: {len(matches)} fillers detected "
          f"in {args.transcript.name} ({len(words)} words, "
          f"{transcript.get('duration_seconds', 0):.1f}s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""v1.1 A3 — chapter markers for YouTube descriptions.

Detects chapter breaks in a project's transcript and formats them as the
`MM:SS Title` list YouTube parses out of a video description. YouTube's
rules (verified against YouTube Help "Video chapters"): the FIRST timestamp
must be 00:00 or the whole list is silently ignored, there must be at least
three timestamps in ascending order, and each chapter must be ≥10 seconds
long. We always emit 00:00 first; the ≥3-chapters rule is surfaced in the
UI rather than fabricated here.

Detection heuristic (v1.1 scope — deliberately NOT topic modeling):
a chapter break is a long pause (>PAUSE_THRESHOLD_MS between one kept
word's end and the next kept word's start, measured on the SOURCE timeline)
at least MIN_CHAPTER_SPACING_MS of output time since the previous chapter.

Punctuation is intentionally NOT required as a signal: F3's validation
(docs/decisions/0008-f3-scope-narrowing.md) showed Whisper under-punctuates
casual speech, so a "new sentence starts here" test would suppress chapters
exactly where real footage needs them. The pause IS the sentence boundary
for our purposes.

Cut interaction (same lesson as F6's SRT generation): timestamps are mapped
through the KeepRanges onto the OUTPUT timeline, so a chapter can never
land inside a removed region — a pause that spans a cut collapses to the
cut's resume point. A gap *created* by cutting words also counts as a
pause: the jump-cut a removal leaves behind is exactly where a viewer
perceives a break.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from sidecar.app.services.export import (
    KeepRange,
    compute_keep_ranges,
    source_ms_to_output_ms,
    total_output_ms,
)

# A speaker pausing >1.5s in a talking-head video is a deliberate beat —
# shorter gaps are breaths and word-finding (which F3 showed are common).
PAUSE_THRESHOLD_MS = 1500

# YouTube ignores chapter lists with <10s chapters; 30s is our editorial
# floor so a chaptered video doesn't read like a seismograph.
MIN_CHAPTER_SPACING_MS = 30_000

# YouTube's hard per-chapter minimum. The spacing rule covers every chapter
# except the last one's distance to the end of the video, enforced separately.
MIN_CHAPTER_DURATION_MS = 10_000

# "First 3-5 words, capitalized" per the build spec — 4 splits the range.
TITLE_WORD_COUNT = 4

# Function words that read as dangling if a suggested title ends on them
# ("Should I use the" → "Should I use"). Only trimmed from the TAIL (audit P4).
_TITLE_TRAIL_STOP = frozenset({
    "a", "an", "the", "to", "of", "and", "or", "but", "so", "for", "with",
    "in", "on", "at", "is", "was", "that", "this", "my", "your", "our",
})


def _word_ms(w: dict, key: str) -> int:
    return int(round(float(w.get(key, 0.0)) * 1000))


def _kept_word_indices(words: list, keeps: list[KeepRange]) -> list[int]:
    """Indices of words that survive the cuts.

    Membership is decided by the word's MIDPOINT, not its start. A KeepRange
    ends exactly at the following cut's start ms, and source_ms_to_output_ms
    uses inclusive bounds — so the FIRST cut word's start coincides with the
    preceding keep's end and would map to output, wrongly marking a removed
    word as kept (polluting chapter titles with cut words and undercounting
    the jump-cut pause). The midpoint sits strictly inside the word, so it
    lands in a keep iff the word genuinely survives."""
    kept = []
    for i, w in enumerate(words):
        start, end = _word_ms(w, "start"), _word_ms(w, "end")
        mid = (start + end) // 2 if end > start else start
        if source_ms_to_output_ms(mid, keeps) is not None:
            kept.append(i)
    return kept


def _title_from(words: list, kept: list[int], kept_pos: int, overrides: dict[str, str]) -> str:
    """First TITLE_WORD_COUNT kept words from `kept_pos`, F2 text overrides
    applied, trailing punctuation stripped, sentence-capitalized."""
    picked = []
    for idx in kept[kept_pos:kept_pos + TITLE_WORD_COUNT]:
        text = (overrides.get(str(idx)) or words[idx].get("text", "")).strip()
        if not text:
            continue
        # Standalone lowercase "i" reads as a typo in a title (audit P4).
        picked.append("I" if text.lower() == "i" else text)
    # Drop dangling function words at the tail so the suggestion doesn't
    # end mid-phrase ("Should I use the" → "Should I use").
    while len(picked) > 1 and picked[-1].lower().strip(".,;:!?") in _TITLE_TRAIL_STOP:
        picked.pop()
    title = " ".join(picked).strip().rstrip(".,;:!?")
    if not title:
        return "Chapter"
    return title[0].upper() + title[1:]


def generate_chapters(
    transcript: dict[str, Any],
    edits: dict[str, Any],
    fillers: dict[str, Any],
    duration_ms: int,
    existing: list[dict] | None = None,
) -> list[dict[str, Any]]:
    """Derive the chapter list from the transcript + current cuts.

    Chapter identity is `ch-<anchor word index>` — deterministic, so a
    user's `edited_title` survives regeneration as long as the chapter
    still starts at the same word (same scheme as F5's caption ids).
    """
    words = transcript.get("words") or []
    keeps = compute_keep_ranges(transcript, edits, fillers, duration_ms)
    kept = _kept_word_indices(words, keeps)
    if not kept:
        return []

    overrides = edits.get("textOverrides") or {}
    edited_by_id = {
        ch.get("id"): ch.get("edited_title")
        for ch in (existing or [])
        if ch.get("edited_title")
    }

    def make(anchor_pos: int, output_ms: int) -> dict[str, Any]:
        anchor_idx = kept[anchor_pos]
        cid = f"ch-{anchor_idx}"
        return {
            "id": cid,
            "word_id": anchor_idx,
            "output_ms": output_ms,
            "title": _title_from(words, kept, anchor_pos, overrides),
            "edited_title": edited_by_id.get(cid),
        }

    # Chapter 1 is ALWAYS 00:00 (YouTube hard requirement), anchored at the
    # first surviving word even if the video opens with silence.
    chapters = [make(0, 0)]
    last_output_ms = 0

    for pos in range(1, len(kept)):
        prev_w, cur_w = words[kept[pos - 1]], words[kept[pos]]
        gap_ms = _word_ms(cur_w, "start") - _word_ms(prev_w, "end")
        if gap_ms <= PAUSE_THRESHOLD_MS:
            continue
        out_ms = source_ms_to_output_ms(_word_ms(cur_w, "start"), keeps)
        if out_ms is None or out_ms - last_output_ms < MIN_CHAPTER_SPACING_MS:
            continue
        chapters.append(make(pos, out_ms))
        last_output_ms = out_ms

    # The 30s spacing bounds every chapter's distance from the PREVIOUS one,
    # so all but the last are ≥30s long. The final chapter's distance to the
    # END of the output is unbounded, though — a late pause can mint a chapter
    # a second before the video ends. YouTube silently discards the ENTIRE
    # list if any chapter is <10s, so drop a too-short tail. Dropping it can't
    # cascade: the new last chapter was ≥30s ahead of the one removed, so its
    # own distance-to-end is ≥30s.
    if len(chapters) > 1:
        out_total = total_output_ms(keeps)
        if out_total - chapters[-1]["output_ms"] < MIN_CHAPTER_DURATION_MS:
            chapters.pop()

    return chapters


def format_youtube_chapters(chapters: list[dict[str, Any]]) -> str:
    """The copy-paste block for a YouTube description: one `MM:SS Title`
    line per chapter (H:MM:SS past the hour), edited titles winning."""
    lines = []
    for ch in chapters:
        title = (ch.get("edited_title") or ch.get("title") or "Chapter").strip() or "Chapter"
        lines.append(f"{_yt_time(int(ch.get('output_ms', 0)))} {title}")
    return "\n".join(lines)


def _yt_time(ms: int) -> str:
    total = max(0, ms // 1000)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

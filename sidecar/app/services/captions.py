"""F5 caption segment generation.

The transcript is a flat list of words; captions need word *groups*. This
module turns `transcript.json` words + the project's cuts into a list of
`CaptionSegment`s according to a style's `GroupingRules`.

The sidecar owns "what text appears when" — grouping, timing, cut-skipping,
and (for Highlight) which word is emphasized. It does NOT own appearance:
segment `text` is emitted exactly as transcribed (lowercase), and casing /
fonts / colour are the UI's job via the style's RenderingHints.

Word identity: a word is its **integer index** in `transcript["words"]`,
the same identity scheme `fillers.json` and `edits.json` cuts use. (The F5
spec sketch wrote illustrative string ids like "w1"; we use the real int
indices for consistency across the codebase.)
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from sidecar.app.models.captions import CaptionStyle

# Punctuation that ends a clause, used for Editorial's clause-boundary breaks.
CLAUSE_PUNCT = frozenset(",.;:!?")

# Common function words excluded from Highlight's emphasis pick. "Longest
# spoken duration" is a weak emphasis proxy and a held/stretched function
# word ("the", "to"...) often wins without carrying any emphasis. We skip
# these in favour of the next-longest content word. v1 heuristic — revisit
# with real prosody/emphasis detection later.
HIGHLIGHT_STOPWORDS = frozenset({
    "the", "a", "an", "to", "of", "in", "on", "at", "is", "was", "were",
    "be", "been", "and", "or", "but", "so", "that", "this",
})


@dataclass(frozen=True)
class CutRange:
    start_idx: int   # inclusive transcript-word index
    end_idx: int     # inclusive


@dataclass(frozen=True)
class CaptionSegment:
    id: str                        # stable across regenerations for the same span
    start_ms: int
    end_ms: int
    text: str                      # visible caption text, as transcribed
    word_ids: list[int]            # transcript indices this segment covers
    highlight_word_id: int | None  # set only for the Highlight style


# ----------------------------------------------------------------------------
# Cut handling
# ----------------------------------------------------------------------------

def cut_ranges_from_edits(edits: dict[str, Any] | None) -> list[CutRange]:
    """Pull cut ranges out of an `edits.json` payload. Cuts are written by the
    UI with camelCase `startIdx`/`endIdx`; tolerate malformed entries."""
    ranges: list[CutRange] = []
    for c in ((edits or {}).get("cuts") or []):
        try:
            s, e = int(c["startIdx"]), int(c["endIdx"])
        except (KeyError, TypeError, ValueError):
            continue
        ranges.append(CutRange(min(s, e), max(s, e)))
    return ranges


def _cut_index_set(cuts: list[CutRange]) -> set[int]:
    cut: set[int] = set()
    for c in cuts:
        cut.update(range(c.start_idx, c.end_idx + 1))
    return cut


# ----------------------------------------------------------------------------
# Generation
# ----------------------------------------------------------------------------

def generate_segments(
    transcript: dict[str, Any],
    cuts: list[CutRange],
    style: CaptionStyle,
) -> list[CaptionSegment]:
    """Group transcript words into caption segments per `style.grouping`,
    skipping cut words. A cut always ends the current segment, so captions
    jump cleanly across a cut and never display cut words (PRD §F5.6)."""
    words: list[dict[str, Any]] = transcript.get("words") or []
    cut_idx = _cut_index_set(cuts)
    g = style.grouping

    segments: list[CaptionSegment] = []
    current: list[int] = []          # transcript indices in the current segment
    prev_end: float | None = None    # end time (s) of the last word added

    def flush() -> None:
        if current:
            segments.append(_make_segment(current, words, style))
            current.clear()

    for i, w in enumerate(words):
        if i in cut_idx:
            # A cut breaks the run — finalize what we have and skip the word.
            flush()
            prev_end = None
            continue

        if not current:
            current.append(i)
            prev_end = _word_end(w)
            continue

        gap_ms = round((_word_start(w) - (prev_end or 0.0)) * 1000)
        n = len(current)
        last_text = (words[current[-1]].get("text") or "").strip()

        should_break = (
            n >= g.max_words
            or (n >= g.min_words and g.pause_break_ms > 0 and gap_ms > g.pause_break_ms)
            or (
                n >= g.min_words
                and g.break_on_punctuation
                and bool(last_text)
                and last_text[-1] in CLAUSE_PUNCT
            )
        )
        if should_break:
            flush()
        current.append(i)
        prev_end = _word_end(w)

    flush()
    return segments


def _make_segment(
    indices: list[int],
    words: list[dict[str, Any]],
    style: CaptionStyle,
) -> CaptionSegment:
    ids = list(indices)
    seg_words = [words[i] for i in ids]
    text = " ".join((w.get("text") or "").strip() for w in seg_words).strip()
    start_ms = round(_word_start(seg_words[0]) * 1000)
    end_ms = round(_word_end(seg_words[-1]) * 1000)

    highlight_word_id: int | None = None
    if style.grouping.highlight_longest:
        # "Longest spoken duration" as an emphasis proxy (imperfect — a held
        # word or stutter can win; PRD F5 accepts this for v1). Walk words
        # longest-first and take the first non-stopword; if every word in the
        # segment is a function word (rare, very short segments), fall back to
        # the longest. Ties → first by index (sort is stable on -duration).
        ordered = sorted(
            ids,
            key=lambda i: _word_end(words[i]) - _word_start(words[i]),
            reverse=True,
        )
        highlight_word_id = ordered[0]  # longest, the fallback
        for i in ordered:
            if _normalize(words[i].get("text")) not in HIGHLIGHT_STOPWORDS:
                highlight_word_id = i
                break

    # Deterministic id: stable across regenerations for the same word span,
    # so a style re-gen that produces the same grouping keeps the same id —
    # which is what lets Phase 2 preserve user edits across regenerations.
    #
    # Edge case (documented, not fixed in v1): if a cut later splits or shifts
    # a segment's word range, its id changes (different first/last index), so
    # any edited_text keyed to the old span is dropped on regeneration. Correct
    # behaviour — the edit no longer maps to the same words — but users may
    # occasionally be surprised an edit vanished after editing a nearby cut.
    seg_id = f"cap-{ids[0]}-{ids[-1]}"
    return CaptionSegment(
        id=seg_id,
        start_ms=start_ms,
        end_ms=end_ms,
        text=text,
        word_ids=ids,
        highlight_word_id=highlight_word_id,
    )


def _normalize(text: str | None) -> str:
    """Lowercase + strip surrounding punctuation/whitespace, so stopword
    checks match regardless of attached commas/case ("So," -> "so")."""
    return (text or "").strip().lower().strip(".,;:!?\"'")


def _word_start(w: dict[str, Any]) -> float:
    try:
        return float(w.get("start", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _word_end(w: dict[str, Any]) -> float:
    try:
        return float(w.get("end", 0.0))
    except (TypeError, ValueError):
        return 0.0


# ----------------------------------------------------------------------------
# Serialization
# ----------------------------------------------------------------------------

def segment_to_dict(seg: CaptionSegment) -> dict[str, Any]:
    """captions.json segment shape. `edited_text` starts null and is owned by
    the storage/route layer (F5 Phase 2) — generation never sets it."""
    d = asdict(seg)
    d["edited_text"] = None
    return d


def segments_to_dicts(segments: list[CaptionSegment]) -> list[dict[str, Any]]:
    return [segment_to_dict(s) for s in segments]


def regenerate_segments(
    transcript: dict[str, Any],
    cuts: list[CutRange],
    style: CaptionStyle,
    prev_segments: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Regenerate segments for `style`, carrying over user edits (F5 Phase 2c).

    A previous segment's `edited_text` is preserved iff a freshly-generated
    segment covers the EXACT same set of word_ids (set equality). This makes
    edits survive a style change or transcript edit whenever the grouping for
    those words happens to land the same.

    Deliberate simplification: no partial-match preservation. If the grouping
    shifts (e.g. a cut splits the span, or Replace-All changes word counts so
    the boundaries move), the edit is dropped silently rather than guessing
    which new segment it belonged to — partial heuristics produce edits that
    survive-sometimes with no pattern the user can predict.
    """
    fresh = generate_segments(transcript, cuts, style)
    prev_edits: dict[frozenset[int], str] = {}
    for s in (prev_segments or []):
        edited = s.get("edited_text")
        wids = s.get("word_ids")
        if edited and isinstance(wids, list):
            prev_edits[frozenset(wids)] = edited

    out: list[dict[str, Any]] = []
    for seg in fresh:
        d = segment_to_dict(seg)
        carried = prev_edits.get(frozenset(seg.word_ids))
        if carried is not None:
            d["edited_text"] = carried
        out.append(d)
    return out

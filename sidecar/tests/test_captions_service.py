"""F5 caption generation — grouping rules, cut-skipping, Highlight emphasis,
and edit-preserving regeneration. Pure logic; no fixtures, no I/O.

These lock in the grouping behaviour approved at the end of F5 Phase 1.
"""
from __future__ import annotations

from sidecar.app.models.captions import get_style
from sidecar.app.services.captions import (
    CutRange,
    cut_ranges_from_edits,
    generate_segments,
    regenerate_segments,
)


def _transcript(words: list[tuple[str, float, float]]) -> dict:
    """words: list of (text, start_s, end_s)."""
    return {
        "language": "en",
        "duration_seconds": words[-1][2] if words else 0.0,
        "words": [
            {"text": t, "start": s, "end": e, "confidence": 0.9}
            for t, s, e in words
        ],
    }


def _contiguous(texts: list[str], gap: float = 0.1, dur: float = 0.1) -> dict:
    """Build a transcript whose words have tiny inter-word gaps (no pause
    breaks fire), each `dur` long."""
    words, t = [], 0.0
    for txt in texts:
        words.append((txt, round(t, 3), round(t + dur, 3)))
        t += dur + gap
    return _transcript(words)


def _ids(segments) -> list[list[int]]:
    return [s.word_ids for s in segments]


# ---------------------------------------------------------------------------
# Default / Code grouping — word-count caps
# ---------------------------------------------------------------------------

class TestWordCountGrouping:
    def test_default_caps_at_4_words(self) -> None:
        t = _contiguous(["a", "b", "c", "d", "e", "f"])  # no pauses
        segs = generate_segments(t, [], get_style("default"))
        assert _ids(segs) == [[0, 1, 2, 3], [4, 5]]

    def test_code_caps_at_2_words(self) -> None:
        t = _contiguous(["a", "b", "c", "d", "e"])
        segs = generate_segments(t, [], get_style("code"))
        assert _ids(segs) == [[0, 1], [2, 3], [4]]


# ---------------------------------------------------------------------------
# Pause-based breaking (Default: >300ms)
# ---------------------------------------------------------------------------

class TestPauseBreak:
    def test_default_breaks_on_pause_over_300ms(self) -> None:
        # words 0,1,2 contiguous; then a 500ms gap before word 3.
        t = _transcript([
            ("so", 0.0, 0.1), ("last", 0.2, 0.3), ("weekend", 0.4, 0.5),
            ("i", 1.0, 1.1), ("tried", 1.2, 1.3),   # gap 0.5s after word 2
        ])
        segs = generate_segments(t, [], get_style("default"))
        assert _ids(segs) == [[0, 1, 2], [3, 4]]

    def test_no_break_below_min_words_even_on_pause(self) -> None:
        # Big gap after word 0, but min_words=2 means we don't break yet.
        t = _transcript([("a", 0.0, 0.1), ("b", 2.0, 2.1), ("c", 2.2, 2.3)])
        segs = generate_segments(t, [], get_style("default"))
        assert _ids(segs) == [[0, 1, 2]]


# ---------------------------------------------------------------------------
# Editorial — clause punctuation breaks
# ---------------------------------------------------------------------------

class TestEditorialPunctuation:
    def test_breaks_after_clause_punctuation_past_min(self) -> None:
        # 7 contiguous words; word 5 ends in a period. min=5 so the break
        # fires when considering word 6 (current last word ends in '.').
        t = _contiguous(["one", "two", "three", "four", "five", "end.", "next"])
        segs = generate_segments(t, [], get_style("editorial"))
        assert _ids(segs) == [[0, 1, 2, 3, 4, 5], [6]]


# ---------------------------------------------------------------------------
# Highlight — longest-duration emphasis with stopword exclusion
# ---------------------------------------------------------------------------

class TestHighlight:
    def test_picks_longest_content_word_skipping_stopwords(self) -> None:
        # "the" is longest but a stopword → defer to "cat" (next longest).
        t = _transcript([("the", 0.0, 0.5), ("cat", 0.6, 0.9), ("sat", 1.0, 1.2)])
        segs = generate_segments(t, [], get_style("highlight"))
        assert len(segs) == 1
        assert segs[0].highlight_word_id == 1  # "cat"

    def test_falls_back_to_longest_when_all_stopwords(self) -> None:
        t = _transcript([("the", 0.0, 0.3), ("a", 0.4, 0.6), ("to", 0.7, 0.8)])
        segs = generate_segments(t, [], get_style("highlight"))
        assert segs[0].highlight_word_id == 0  # longest, all stopwords

    def test_default_style_has_no_highlight(self) -> None:
        t = _contiguous(["red", "blue"])
        segs = generate_segments(t, [], get_style("default"))
        assert all(s.highlight_word_id is None for s in segs)


# ---------------------------------------------------------------------------
# Cut skipping (F5.6)
# ---------------------------------------------------------------------------

class TestCutSkipping:
    def test_cut_words_excluded_and_segment_breaks_at_cut(self) -> None:
        t = _contiguous(["a", "b", "c", "d", "e", "f"])
        # cut words 2 and 3.
        segs = generate_segments(t, [CutRange(2, 3)], get_style("default"))
        assert _ids(segs) == [[0, 1], [4, 5]]
        # No cut word appears in any segment.
        flat = {i for s in segs for i in s.word_ids}
        assert 2 not in flat and 3 not in flat

    def test_consecutive_cuts_jump_cleanly(self) -> None:
        t = _contiguous(["a", "b", "c", "d", "e", "f", "g"])
        segs = generate_segments(t, [CutRange(1, 2), CutRange(4, 5)], get_style("default"))
        assert _ids(segs) == [[0], [3], [6]]


class TestCutRangesFromEdits:
    def test_parses_camelcase_int_indices(self) -> None:
        edits = {"cuts": [{"startIdx": 5, "endIdx": 7}, {"startIdx": 1, "endIdx": 1}]}
        ranges = cut_ranges_from_edits(edits)
        assert ranges == [CutRange(5, 7), CutRange(1, 1)]

    def test_tolerates_malformed_entries(self) -> None:
        edits = {"cuts": [{"startIdx": 2, "endIdx": 4}, {"oops": True}, {}]}
        assert cut_ranges_from_edits(edits) == [CutRange(2, 4)]

    def test_none_and_missing(self) -> None:
        assert cut_ranges_from_edits(None) == []
        assert cut_ranges_from_edits({}) == []


# ---------------------------------------------------------------------------
# Regeneration with edit preservation (Phase 2c)
# ---------------------------------------------------------------------------

class TestRegeneration:
    def test_preserves_edit_when_word_ids_match_exactly(self) -> None:
        t = _contiguous(["red", "blue", "green"])  # one segment [0,1,2]
        prev = [{"word_ids": [0, 1, 2], "edited_text": "CUSTOM"}]
        out = regenerate_segments(t, [], get_style("default"), prev)
        assert len(out) == 1
        assert out[0]["word_ids"] == [0, 1, 2]
        assert out[0]["edited_text"] == "CUSTOM"

    def test_drops_edit_when_word_ids_differ(self) -> None:
        t = _contiguous(["red", "blue", "green"])  # produces [0,1,2]
        prev = [{"word_ids": [0, 1], "edited_text": "CUSTOM"}]  # different span
        out = regenerate_segments(t, [], get_style("default"), prev)
        assert out[0]["edited_text"] is None

    def test_fresh_segments_have_null_edited_text(self) -> None:
        t = _contiguous(["a", "b"])
        out = regenerate_segments(t, [], get_style("default"), None)
        assert all(s["edited_text"] is None for s in out)


# ---------------------------------------------------------------------------
# Style resolution
# ---------------------------------------------------------------------------

class TestStyleResolution:
    def test_unknown_style_falls_back_to_default(self) -> None:
        assert get_style("bogus").id == "default"
        assert get_style(None).id == "default"

    def test_deterministic_segment_ids(self) -> None:
        t = _contiguous(["a", "b", "c", "d"])
        segs = generate_segments(t, [], get_style("default"))
        assert segs[0].id == "cap-0-3"

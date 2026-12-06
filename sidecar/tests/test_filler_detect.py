"""Pure-logic tests for `sidecar.app.services.filler_detect`.

F3 v1.0 scope (see docs/decisions/0008-f3-scope-narrowing.md): only the
rules that survive Whisper transcription reliably —
  - Multi-word phrases: "you know", "I mean"
  - Naive single words: actually, basically, literally

um/uh/ah/er/hmm and the like/so context rules were REMOVED after
validation showed Whisper drops the former and under-punctuates such
that the latter can't fire. The "removed scope" class below is a
regression guard that they stay gone from the default list.
"""
from __future__ import annotations

import pytest

from sidecar.app.services.filler_detect import (
    DEFAULT_FILLERS,
    CONF_MULTI_WORD,
    CONF_NAIVE_SINGLE,
    LOW_TRANSCRIPTION_PENALTY,
    FillerMatch,
    detect_fillers,
    normalize,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _word(text: str, start: float = 0.0, end: float = 0.5, confidence: float = 0.95) -> dict:
    return {"text": text, "start": start, "end": end, "confidence": confidence}


def _transcript(text: str, *, word_confidence: float = 0.95) -> dict:
    """Build a transcript from a space-separated string. Each token is a
    word with 200ms spacing. Punctuation stays attached to the preceding
    token (Whisper's behavior)."""
    tokens = text.split()
    words = []
    t = 0.0
    for tok in tokens:
        words.append(_word(tok, start=t, end=t + 0.15, confidence=word_confidence))
        t += 0.2
    return {"language": "en", "duration_seconds": t, "words": words}


# ---------------------------------------------------------------------------
# normalize
# ---------------------------------------------------------------------------

class TestNormalize:
    @pytest.mark.parametrize("raw, expected", [
        ("actually", "actually"),
        ("Actually,", "actually"),
        ("ACTUALLY", "actually"),
        ("know.", "know"),
        ("  mean  ", "mean"),
        ('"know,"', "know"),
        ("", ""),
    ])
    def test_strips_case_and_punctuation(self, raw: str, expected: str) -> None:
        assert normalize(raw) == expected


# ---------------------------------------------------------------------------
# Default list — the v1.0 narrowed scope contract
# ---------------------------------------------------------------------------

class TestDefaultList:
    def test_default_list_is_the_narrowed_five(self) -> None:
        assert DEFAULT_FILLERS == [
            "you know", "I mean", "actually", "basically", "literally",
        ]


# ---------------------------------------------------------------------------
# Naive single-word: actually, basically, literally
# ---------------------------------------------------------------------------

class TestNaiveSingleFillers:
    @pytest.mark.parametrize("word", ["actually", "basically", "literally"])
    def test_single_filler_is_caught_anywhere(self, word: str) -> None:
        t = _transcript(f"the {word} thing here")
        matches = detect_fillers(t)
        assert len(matches) == 1
        assert matches[0].phrase == word
        assert matches[0].word_ids == [1]
        assert matches[0].confidence == CONF_NAIVE_SINGLE

    def test_naive_matches_regardless_of_position(self) -> None:
        """Naive = matched wherever it appears, no context check. This is
        the accepted false-positive surface (content uses of 'actually')."""
        t = _transcript("the API is what actually matters here")
        matches = detect_fillers(t)
        assert any(m.phrase == "actually" for m in matches)

    def test_case_insensitive(self) -> None:
        t = _transcript("Basically you just do this")
        matches = detect_fillers(t)
        assert matches and matches[0].phrase == "basically"

    def test_low_transcription_confidence_penalizes(self) -> None:
        t = _transcript("the actually thing", word_confidence=0.3)
        matches = detect_fillers(t)
        assert matches[0].confidence == round(CONF_NAIVE_SINGLE - LOW_TRANSCRIPTION_PENALTY, 3)

    def test_supports_score_key(self) -> None:
        t = {
            "language": "en", "duration_seconds": 0.5,
            "words": [{"text": "actually", "start": 0, "end": 0.2, "score": 0.4}],
        }
        matches = detect_fillers(t)
        assert matches[0].confidence == round(CONF_NAIVE_SINGLE - LOW_TRANSCRIPTION_PENALTY, 3)

    def test_user_can_disable_via_settings_override(self) -> None:
        """The settings.json escape hatch: removing actually/basically/
        literally from the list stops them being flagged."""
        t = _transcript("the API is what actually matters")
        matches = detect_fillers(t, filler_list=["you know", "I mean"])
        assert not any(m.phrase == "actually" for m in matches)


# ---------------------------------------------------------------------------
# Multi-word: `you know`, `i mean`
# ---------------------------------------------------------------------------

class TestMultiWordFillers:
    def test_you_know_is_a_single_match(self) -> None:
        t = _transcript("it appears you know right here")
        matches = detect_fillers(t)
        you_know = [m for m in matches if m.phrase == "you know"]
        assert len(you_know) == 1
        assert len(you_know[0].word_ids) == 2
        assert you_know[0].word_ids[1] - you_know[0].word_ids[0] == 1

    def test_i_mean_at_start(self) -> None:
        t = _transcript("I mean that's pretty much it")
        matches = [m for m in detect_fillers(t) if m.phrase == "i mean"]
        assert matches and matches[0].word_ids == [0, 1]

    def test_multi_word_caught_without_commas(self) -> None:
        """The validation finding: Whisper doesn't comma-wrap these on
        real speech, and the v1.0 rule doesn't require it. Catch anyway."""
        t = _transcript("not because you know it's better")
        matches = [m for m in detect_fillers(t) if m.phrase == "you know"]
        assert len(matches) == 1

    def test_multi_word_confidence(self) -> None:
        t = _transcript("you know it's complicated")
        matches = detect_fillers(t)
        assert matches[0].confidence == CONF_MULTI_WORD

    def test_non_consecutive_does_not_match(self) -> None:
        t = _transcript("you should know the answer")
        matches = [m for m in detect_fillers(t) if m.phrase == "you know"]
        assert matches == []


# ---------------------------------------------------------------------------
# Removed scope — regression guards that the validation-killed rules
# stay killed in the default configuration.
# ---------------------------------------------------------------------------

class TestRemovedScopeStaysRemoved:
    @pytest.mark.parametrize("word", ["um", "uh", "ah", "er", "hmm"])
    def test_unambiguous_fillers_no_longer_detected(self, word: str) -> None:
        """Whisper drops these from transcripts, so even if one somehow
        appears we don't flag it by default — they're off the list."""
        t = _transcript(f"hello {word} world")
        assert detect_fillers(t) == []

    def test_like_is_never_flagged_by_default(self) -> None:
        """The comma-context 'like' rule is gone. Neither filler-like
        ('so, like, here') nor comparative-like ('works like magic') is
        flagged now — 'like' simply isn't on the default list."""
        assert detect_fillers(_transcript("so like here it is")) == []
        assert detect_fillers(_transcript("it works like magic")) == []

    def test_so_is_never_flagged_by_default(self) -> None:
        """Sentence-initial 'so' rule removed."""
        assert detect_fillers(_transcript("So I was thinking about it")) == []
        assert detect_fillers(_transcript("That was easy. So now we try")) == []

    def test_user_can_still_add_a_custom_single_word(self) -> None:
        """Even though um/like aren't defaults, a user who edits
        settings.json to add one gets naive matching for it. This is the
        documented escape hatch."""
        t = _transcript("hello um world")
        matches = detect_fillers(t, filler_list=["um", "you know"])
        assert any(m.phrase == "um" for m in matches)


# ---------------------------------------------------------------------------
# Output ordering + match shape
# ---------------------------------------------------------------------------

class TestOutputShape:
    def test_matches_sorted_by_first_word_id(self) -> None:
        t = _transcript("you know basically I mean we don't actually need this")
        matches = detect_fillers(t)
        word_ids = [m.word_ids[0] for m in matches]
        assert word_ids == sorted(word_ids)

    def test_returns_FillerMatch_instances(self) -> None:
        t = _transcript("actually hi")
        matches = detect_fillers(t)
        assert all(isinstance(m, FillerMatch) for m in matches)

    def test_to_dict_round_trip(self) -> None:
        t = _transcript("actually hi")
        m = detect_fillers(t)[0]
        d = m.to_dict()
        assert set(d.keys()) == {"word_ids", "phrase", "confidence", "start_ms", "end_ms"}
        assert isinstance(d["start_ms"], int)
        assert isinstance(d["end_ms"], int)

    def test_start_and_end_ms_from_word_timing(self) -> None:
        t = _transcript("actually hi", word_confidence=0.95)
        m = detect_fillers(t)[0]
        assert m.start_ms == 0
        assert m.end_ms == 150


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_empty_transcript(self) -> None:
        assert detect_fillers({}) == []
        assert detect_fillers({"words": []}) == []

    def test_no_words_key(self) -> None:
        assert detect_fillers({"language": "en"}) == []

    def test_unknown_word_passes_through(self) -> None:
        t = _transcript("the quick brown fox jumps")
        assert detect_fillers(t) == []

    def test_empty_custom_list_detects_nothing(self) -> None:
        t = _transcript("you know it is actually fine")
        assert detect_fillers(t, filler_list=[]) == []

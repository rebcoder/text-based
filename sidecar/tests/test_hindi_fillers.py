"""v1.1 A2 — Hindi/Hinglish filler lists + language-aware list selection.

Covers: Devanagari normalization (danda stripping), the new default lists,
get_active_filler_list's language switch, code-switched detection in 'en'
transcripts, and the deliberate exclusion of वो.

Real-speech validation is IMPOSSIBLE here — no Hindi/Hinglish casual
sample exists in the repo. These tests prove the plumbing runs and matches
what it's told to match, nothing about real-world precision/recall.
"""
from __future__ import annotations

from sidecar.app.services.filler_detect import (
    DEFAULT_HINDI_FILLERS,
    DEFAULT_HINGLISH_FILLERS,
    detect_fillers,
    normalize,
)
from sidecar.app.services.settings import get_active_filler_list


def _transcript(texts: list[str], language: str = "en") -> dict:
    return {
        "language": language,
        "duration_seconds": len(texts) * 1.0,
        "words": [
            {"text": t, "start": i * 1.0, "end": i * 1.0 + 0.8, "confidence": 0.95}
            for i, t in enumerate(texts)
        ],
    }


class TestNormalization:
    def test_danda_stripped(self) -> None:
        assert normalize("मतलब।") == "मतलब"
        assert normalize("शुरू॥") == "शुरू"

    def test_devanagari_untouched_by_lower(self) -> None:
        assert normalize("यार,") == "यार"


class TestDefaults:
    def test_wo_pronoun_excluded(self) -> None:
        assert "वो" not in DEFAULT_HINDI_FILLERS
        assert "wo" not in DEFAULT_HINGLISH_FILLERS
        assert "woh" not in DEFAULT_HINGLISH_FILLERS

    def test_hinglish_entries_are_not_english_words(self) -> None:
        # The safety property the naive matcher relies on: nothing in the
        # romanized list collides with a real English word.
        english_words = {"but", "so", "just", "okay", "good", "bus"}
        assert not set(DEFAULT_HINGLISH_FILLERS) & english_words


class TestActiveListSelection:
    def test_en_gets_english_plus_hinglish_not_devanagari(self) -> None:
        active = get_active_filler_list(None, language="en")
        assert "matlab" in active and "yaar" in active
        assert "you know" in active
        assert "मतलब" not in active

    def test_hi_adds_devanagari(self) -> None:
        active = get_active_filler_list(None, language="hi")
        assert "मतलब" in active and "हाँ तो" in active
        assert "matlab" in active          # romanized still checked
        assert "you know" in active        # code-switched English too

    def test_user_empty_hindi_list_disables_group(self) -> None:
        settings = {"fillers": {"english": ["actually"], "hindi": [], "hinglish": []}}
        active = get_active_filler_list(settings, language="hi")
        assert active == ["actually"]

    def test_missing_hinglish_key_falls_back_to_defaults(self) -> None:
        # Pre-A2 settings.json: english + hindi keys only.
        settings = {"fillers": {"english": ["actually"], "hindi": []}}
        active = get_active_filler_list(settings, language="en")
        assert "matlab" in active

    def test_dedupe_is_case_insensitive_and_order_preserving(self) -> None:
        settings = {"fillers": {"english": ["Matlab", "actually"],
                                "hinglish": ["matlab", "yaar"], "hindi": []}}
        active = get_active_filler_list(settings, language="en")
        assert active == ["Matlab", "actually", "yaar"]


class TestDetection:
    def test_code_switched_matlab_in_english_sentence(self) -> None:
        t = _transcript(["so", "matlab,", "what", "I", "want", "to", "say"])
        active = get_active_filler_list(None, language="en")
        matches = detect_fillers(t, filler_list=active)
        assert [m.phrase for m in matches] == ["matlab"]
        assert matches[0].word_ids == [1]

    def test_devanagari_single_and_phrase_in_hi_transcript(self) -> None:
        t = _transcript(
            ["हाँ", "तो", "दोस्तों,", "मतलब।", "आज", "हम", "शुरू", "करते"],
            language="hi",
        )
        active = get_active_filler_list(None, language="hi")
        matches = detect_fillers(t, filler_list=active)
        phrases = [m.phrase for m in matches]
        assert "हाँ तो" in phrases      # phrase beats constituent तो
        assert "मतलब" in phrases        # danda stripped, matched
        # हाँ तो consumed words 0-1, so bare तो must not double-match.
        assert phrases.count("तो") == 0

    def test_wo_never_flagged(self) -> None:
        t = _transcript(["वो", "वीडियो", "अच्छा", "है"], language="hi")
        active = get_active_filler_list(None, language="hi")
        matches = detect_fillers(t, filler_list=active)
        assert all(0 not in m.word_ids for m in matches)

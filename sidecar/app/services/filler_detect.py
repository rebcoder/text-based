"""F3 — verbal-tic detection.

Pattern-matching over the transcript's word list. No ML, no fuzzy
matching, no audio analysis.

SCOPE NARROWED IN v1.0 (see docs/decisions/0008-f3-scope-narrowing.md):
Validation against a real recording (test-4-scripted.mp4) showed that
WhisperX silently drops um/uh/ah/er/hmm from its transcripts entirely,
and emits too little punctuation on casual speech for comma-context
rules (the old `like`/`so` handling) to fire. So those rules are gone —
they could never match real footage. What survives transcription
reliably, and is therefore all we detect:

  Multi-word phrases      "you know", "I mean"     (matched as
                                                    consecutive words)
  Naive single words      actually, basically,     (matched wherever
                          literally                 they appear)

Every single-word entry is matched naively (any occurrence). Multi-word
entries (containing a space) are matched as consecutive word sequences.
A user can add their own words via settings.json — a custom single word
is matched naively, a custom phrase as a sequence.

Confidence (0.0-1.0) is a hint for the UI — every detected tic is shown
to the user; no threshold gating. v1.0 doesn't tune off it.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any

logger = logging.getLogger("textbased.filler_detect")


# ---------------------------------------------------------------------------
# Default tic list — English only for v1. Hindi (PRD §F3.9) is v1.1.
#
# Single words are matched naively; phrases (with a space) as sequences.
# ---------------------------------------------------------------------------

# Single-word tics matched wherever they appear. This is a known
# false-positive surface (content uses of "actually" etc.), accepted for
# v1.0 — the review modal lets the user deselect false positives.
DEFAULT_SINGLE_FILLERS: frozenset[str] = frozenset({
    "actually", "basically", "literally",
})

# Multi-word tics matched as consecutive words on the normalized stream.
MULTI_WORD_FILLERS: tuple[tuple[str, ...], ...] = (
    ("you", "know"),
    ("i", "mean"),
)

# The user-facing default list (settings.json seed + UI). Ordered
# phrases-first to read naturally; detection order is independent.
DEFAULT_FILLERS: list[str] = [
    "you know", "I mean", "actually", "basically", "literally",
]

# ---------------------------------------------------------------------------
# v1.1 A2 — Hindi + Hinglish tic lists. Same naive architecture as English
# (single words matched anywhere, phrases as sequences) — NOT context rules,
# per the F3 lesson (docs/decisions/0008-f3-scope-narrowing.md): Whisper's
# punctuation is too unreliable to build on, in any language.
#
# UNVALIDATED against real Hindi/Hinglish casual speech — no such sample
# exists in the repo. List curated from Hinglish discourse-marker usage;
# precision/recall on real creator footage is unknown until one is recorded.
# ---------------------------------------------------------------------------

# Devanagari forms — matched when the transcript's language is 'hi' (Whisper
# outputs Devanagari script in hi mode). Per-entry false-positive notes:
#   मतलब   "matlab" (= "I mean") — the classic Hindi filler; low FP risk
#   यार    "yaar" — filler/interjection; low FP risk in monologue
#   बस     "bas" (= "that's it / just") — moderate FP (legit adverb uses)
#   तो     "toh" (= "so") — real conjunction, higher FP; kept because it's
#           among the most frequent Hindi fillers and the review modal
#           exists precisely to deselect content uses
#   अच्छा  "accha" (= "okay/I see") — discourse marker; moderate FP as
#           the adjective "good"
#   हाँ तो  "haan toh" (= "so yes...") — the video-opener filler, matched
#           as a phrase (phrases are the safest rule type we have)
# Deliberately EXCLUDED: वो ("wo/woh") — it's the pronoun "that/he/she" and
# appears in nearly every Hindi sentence; naive matching can't tell the
# hesitation use from the pronoun, and flooding the review modal with
# false positives would bury the real tics.
DEFAULT_HINDI_FILLERS: list[str] = [
    "हाँ तो", "मतलब", "यार", "बस", "तो", "अच्छा",
]

# Romanized forms for CODE-SWITCHED speech: Indian creators speaking
# English drop these mid-sentence, and Whisper's en mode transcribes them
# romanized. None of these collide with real English words, so the naive
# match stays safe even in a pure-English transcript. Checked in EVERY
# language mode (PRD §3 persona code-switches constantly).
DEFAULT_HINGLISH_FILLERS: list[str] = [
    "matlab", "yaar", "toh", "bas", "accha", "acha",
]


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FillerMatch:
    """A single detected tic — one or more consecutive words. word_ids
    are the integer indices of the words in the transcript's `words`
    array, in transcript order. This matches F2's CutRange indexing so
    the UI can hand the match straight to the cut machinery."""
    word_ids: list[int]
    phrase: str             # normalized; e.g. "you know", "actually"
    confidence: float       # 0.0-1.0
    start_ms: int
    end_ms: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

# Includes the Devanagari danda/double-danda (।॥) — Whisper's hi mode
# attaches them to word text the way en mode attaches periods (v1.1 A2).
_STRIP_CHARS = ".,!?;:\"।॥"


def normalize(text: str) -> str:
    """Lowercase + strip whitespace + strip surrounding punctuation.

    Whisper attaches punctuation to word text — "know," rather than
    "know". Without normalization, the tic list never matches. (lower()
    is a no-op for Devanagari; harmless.)
    """
    return text.lower().strip().strip(_STRIP_CHARS).strip()


# ---------------------------------------------------------------------------
# Confidence scoring
# ---------------------------------------------------------------------------

CONF_MULTI_WORD = 0.60
CONF_NAIVE_SINGLE = 0.80

LOW_TRANSCRIPTION_CONFIDENCE = 0.60
LOW_TRANSCRIPTION_PENALTY = 0.20


def _word_confidence(word: dict) -> float:
    """WhisperX exposes confidence under either `score` (align output)
    or `confidence` (our normalized schema). Tolerate both."""
    val = word.get("score")
    if val is None:
        val = word.get("confidence", 1.0)
    try:
        return float(val)
    except (TypeError, ValueError):
        return 1.0


def _apply_transcription_confidence_penalty(
    base: float, word_indices: list[int], words: list[dict]
) -> float:
    """If any constituent word's transcription confidence is below
    LOW_TRANSCRIPTION_CONFIDENCE, deduct LOW_TRANSCRIPTION_PENALTY. The
    word might not actually be what Whisper said it was."""
    if any(_word_confidence(words[i]) < LOW_TRANSCRIPTION_CONFIDENCE for i in word_indices):
        return max(0.0, round(base - LOW_TRANSCRIPTION_PENALTY, 3))
    return round(base, 3)


# ---------------------------------------------------------------------------
# Match builders
# ---------------------------------------------------------------------------

def _make_match(
    words: list[dict], indices: list[int], phrase: str, base_confidence: float,
) -> FillerMatch:
    return FillerMatch(
        word_ids=indices,
        phrase=phrase,
        confidence=_apply_transcription_confidence_penalty(base_confidence, indices, words),
        start_ms=int(round(words[indices[0]]["start"] * 1000)),
        end_ms=int(round(words[indices[-1]]["end"] * 1000)),
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def detect_fillers(
    transcript: dict,
    filler_list: list[str] | None = None,
) -> list[FillerMatch]:
    """Scan transcript['words'] for verbal-tic patterns. Returns matches
    in transcript order (sorted by first word_id). Matches don't overlap.

    `filler_list` lets callers override the defaults from settings.json.
    Entries with a space are treated as multi-word phrases; entries
    without are matched naively wherever they appear.
    """
    words = transcript.get("words", [])
    if not isinstance(words, list) or not words:
        return []

    if filler_list is None:
        active_single = DEFAULT_SINGLE_FILLERS
        active_multi = MULTI_WORD_FILLERS
    else:
        normalized = {normalize(f) for f in filler_list if normalize(f)}
        active_single = frozenset(f for f in normalized if " " not in f)
        active_multi = tuple(tuple(p.split()) for p in normalized if " " in p)

    # Pre-normalize every word once.
    norms = [normalize(w.get("text", "")) for w in words]

    matches: list[FillerMatch] = []
    consumed: set[int] = set()  # word indices already in a match

    # Pass 1 — multi-word phrases first so they win over a constituent
    # single-word match (e.g. "you know" beats matching "you" alone if a
    # user ever added "you" to their single-word list).
    for phrase_tuple in active_multi:
        n = len(phrase_tuple)
        for i in range(0, len(words) - n + 1):
            if any((i + k) in consumed for k in range(n)):
                continue
            if all(norms[i + k] == phrase_tuple[k] for k in range(n)):
                indices = list(range(i, i + n))
                matches.append(_make_match(
                    words, indices, " ".join(phrase_tuple), CONF_MULTI_WORD,
                ))
                consumed.update(indices)

    # Pass 2 — single-word tics, matched naively.
    for i, norm in enumerate(norms):
        if i in consumed or not norm:
            continue
        if norm in active_single:
            matches.append(_make_match(words, [i], norm, CONF_NAIVE_SINGLE))
            consumed.add(i)

    matches.sort(key=lambda m: m.word_ids[0])
    logger.info("detected %d verbal-tic matches", len(matches))
    return matches

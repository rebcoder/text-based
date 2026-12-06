"""F5 caption style definitions.

A caption *style* bundles two things:

  - `grouping`  — how transcript words are chunked into caption segments
                  (the sidecar owns "what text appears when").
  - `rendering` — declarative hints the Angular UI maps to CSS + design
                  tokens (the UI owns "how it looks"). The sidecar never
                  renders pixels; these are just so the API can describe a
                  style without the UI hardcoding all four.

Four styles ship in v1.0 (PRD §F5.2); customization is explicitly out of
scope. See `sidecar/app/services/captions.py` for how `grouping` drives
segment generation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

StyleId = Literal["default", "highlight", "editorial", "code"]


@dataclass(frozen=True)
class GroupingRules:
    """How words are chunked into caption segments.

    A segment ends when ANY break condition fires (checked before adding the
    next word), in priority order:
      1. it already holds `max_words` (hard cap), OR
      2. it holds >= `min_words` and the gap to the next word exceeds
         `pause_break_ms` (a natural spoken pause), OR
      3. it holds >= `min_words`, `break_on_punctuation` is set, and the last
         word ends in clause punctuation (, . ; : ! ?).
    A cut always ends the current segment (handled by the generator), so no
    segment ever bridges a cut.
    """
    min_words: int
    max_words: int
    pause_break_ms: int          # inter-word gap that forces a break (0 = off)
    break_on_punctuation: bool   # break after clause punctuation
    highlight_longest: bool      # tag the longest-duration word (Highlight)


@dataclass(frozen=True)
class RenderingHints:
    """Declarative style hints for the UI. NOT pixels — the Angular caption
    overlay maps these to CSS classes + design tokens (see F5 Phase 3d)."""
    font_family: str          # design-token family: 'sans' | 'serif' | 'mono'
    font_weight: int
    italic: bool
    text_transform: str       # 'uppercase' | 'lowercase' | 'none'
    stroke_px: int            # black text-stroke width (0 = none)
    shadow: bool              # subtle drop shadow instead of / with stroke
    accent_highlight: bool    # render highlight_word_id with --accent bg
    position_bottom_pct: int  # vertical position as % of video height


@dataclass(frozen=True)
class CaptionStyle:
    id: StyleId
    name: str
    grouping: GroupingRules
    rendering: RenderingHints


# The four v1.0 presets. Grouping numbers come straight from PRD §F5.1 +
# the F5 build spec; rendering hints mirror the Phase 3d style table.
#
# Casing note: transcripts come out of Whisper all-lowercase, so casing is a
# pure presentation choice applied via CSS text-transform — the segment text
# the sidecar emits stays exactly as transcribed. Default/Highlight use
# UPPERCASE (punchy YouTube look); Code stays lowercase; Editorial leaves
# casing alone (the UI capitalizes the first letter for a sentence feel).
STYLES: dict[str, CaptionStyle] = {
    "default": CaptionStyle(
        id="default", name="Default",
        grouping=GroupingRules(
            min_words=2, max_words=4, pause_break_ms=300,
            break_on_punctuation=False, highlight_longest=False,
        ),
        rendering=RenderingHints(
            font_family="sans", font_weight=700, italic=False,
            text_transform="uppercase", stroke_px=2, shadow=False,
            accent_highlight=False, position_bottom_pct=14,
        ),
    ),
    "highlight": CaptionStyle(
        id="highlight", name="Highlight",
        # Same grouping as Default; the only difference is the emphasis tag.
        grouping=GroupingRules(
            min_words=2, max_words=4, pause_break_ms=300,
            break_on_punctuation=False, highlight_longest=True,
        ),
        rendering=RenderingHints(
            font_family="sans", font_weight=700, italic=False,
            text_transform="uppercase", stroke_px=2, shadow=False,
            accent_highlight=True, position_bottom_pct=14,
        ),
    ),
    "editorial": CaptionStyle(
        id="editorial", name="Editorial",
        # Longer, deliberate segments. Breaks at clause boundaries, but ALSO
        # at a *large* pause (>600ms). Why the pause fallback: Whisper barely
        # punctuates casual speech — F3 validation found only a handful of
        # commas/periods across a whole real clip (see ADR 0008 / PRD §F3 v1.0
        # scope note). Punctuation-only breaking would therefore collapse into
        # robotic, uniform 8-word blocks on real footage, so we treat a clear
        # spoken pause as a clause boundary too.
        grouping=GroupingRules(
            min_words=5, max_words=8, pause_break_ms=600,
            break_on_punctuation=True, highlight_longest=False,
        ),
        rendering=RenderingHints(
            font_family="serif", font_weight=500, italic=True,
            text_transform="none", stroke_px=0, shadow=True,
            accent_highlight=False, position_bottom_pct=18,
        ),
    ),
    "code": CaptionStyle(
        id="code", name="Code",
        grouping=GroupingRules(
            min_words=1, max_words=2, pause_break_ms=300,
            break_on_punctuation=False, highlight_longest=False,
        ),
        rendering=RenderingHints(
            font_family="mono", font_weight=500, italic=False,
            text_transform="lowercase", stroke_px=2, shadow=False,
            accent_highlight=False, position_bottom_pct=14,
        ),
    ),
}

DEFAULT_STYLE_ID: StyleId = "default"


def get_style(style_id: str | None) -> CaptionStyle:
    """Resolve a style id to its CaptionStyle, falling back to Default for
    unknown/None ids (defensive — a stale captions.json shouldn't crash)."""
    return STYLES.get(style_id or "", STYLES[DEFAULT_STYLE_ID])


def style_to_dict(style: CaptionStyle) -> dict:
    """JSON-friendly view of a style (for GET /captions style metadata)."""
    return {
        "id": style.id,
        "name": style.name,
        "rendering": {
            "font_family": style.rendering.font_family,
            "font_weight": style.rendering.font_weight,
            "italic": style.rendering.italic,
            "text_transform": style.rendering.text_transform,
            "stroke_px": style.rendering.stroke_px,
            "shadow": style.rendering.shadow,
            "accent_highlight": style.rendering.accent_highlight,
            "position_bottom_pct": style.rendering.position_bottom_pct,
        },
    }

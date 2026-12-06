"""F6 burn-in caption rendering with Pillow.

Stock FFmpeg builds often lack the libass/drawtext filters (Homebrew's does),
so instead of asking ffmpeg to render text we render each
caption segment to a transparent PNG here and composite it with the plain
`overlay` filter (see ADR 0010). Bonus: pixel-exact control to match the F5
in-app overlay — same casing, stroke, accent plate, and bottom-% position.

Fonts: the UI's Geist/Fraunces/JetBrains Mono ship as WOFF2, which FreeType
here can't be relied on to load, so we use the macOS system equivalents that
keep the sans/serif/mono distinction (Arial Bold / Georgia Italic / Menlo).
Known limits: macOS font paths only (other platforms fall back to Pillow's
built-in font), and Latin script only. There is no complex-text shaping, so
other scripts are refused before export (see burn_in_unsupported_reason in
export.py) rather than rendered as boxes.
"""
from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

# family → ordered candidate font files (first that loads wins).
_FONT_CANDIDATES: dict[str, list[str]] = {
    "sans": [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ],
    "serif": [
        "/System/Library/Fonts/Supplemental/Georgia Italic.ttf",
        "/System/Library/Fonts/Supplemental/Georgia.ttf",
    ],
    "mono": [
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
    ],
}

# style id → (font family, casing, bottom % of video height). Mirrors the F5
# overlay.
STYLE_RENDER: dict[str, tuple[str, str, int]] = {
    "default": ("sans", "upper", 14),
    "highlight": ("sans", "upper", 14),
    "editorial": ("serif", "sentence", 18),
    "code": ("mono", "lower", 14),
}

_WHITE = (255, 255, 255, 255)
_BLACK = (0, 0, 0, 255)
_ACCENT = (212, 255, 58, 255)   # --accent #d4ff3a
_DARK = (10, 10, 10, 255)       # --bg-0


def _load_font(family: str, size: int) -> ImageFont.FreeTypeFont:
    for path in _FONT_CANDIDATES.get(family, []):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def apply_case(text: str, casing: str) -> str:
    if casing == "upper":
        return text.upper()
    if casing == "lower":
        return text.lower()
    if casing == "sentence" and text:
        return text[0].upper() + text[1:]
    return text


def render_caption(
    words: list[tuple[str, bool]], style_id: str, out_w: int, out_h: int,
) -> Image.Image:
    """Render one caption (list of (word, is_accent)) to a full-frame
    transparent RGBA image, positioned like the F5 overlay."""
    family, casing, bottom_pct = STYLE_RENDER.get(style_id, STYLE_RENDER["default"])
    size = max(16, round(out_h * 0.055))
    font = _load_font(family, size)
    stroke = max(2, round(size * 0.08))
    ascent, descent = font.getmetrics()
    line_h = ascent + descent + stroke * 2
    space_w = round(size * 0.28)
    pad = round(size * 0.16)             # accent plate horizontal padding
    max_w = out_w * 0.88

    if casing == "sentence":
        # Only the segment's first letter (like the F5 overlay's ::first-letter),
        # NOT every word — applying per-word would Title-Case everything.
        cased = [(t, acc) for t, acc in words if t]
        if cased:
            t0, a0 = cased[0]
            cased[0] = (t0[0].upper() + t0[1:], a0)
    else:
        cased = [(apply_case(t, casing), acc) for t, acc in words if t]
    img = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    def word_w(text: str) -> int:
        return round(draw.textlength(text, font=font))

    # --- greedy word-wrap into lines within max_w ---
    lines: list[list[tuple[str, bool, int]]] = []   # (text, accent, width)
    cur: list[tuple[str, bool, int]] = []
    cur_w = 0
    for text, acc in cased:
        w = word_w(text) + (pad * 2 if acc else 0)
        add = w + (space_w if cur else 0)
        if cur and cur_w + add > max_w:
            lines.append(cur)
            cur, cur_w = [], 0
            add = w
        cur.append((text, acc, w))
        cur_w += add
    if cur:
        lines.append(cur)
    if not lines:
        return img

    total_h = len(lines) * line_h
    bottom_y = round(out_h * (1 - bottom_pct / 100))
    top_y = bottom_y - total_h

    for i, line in enumerate(lines):
        line_w = sum(w for _, _, w in line) + space_w * (len(line) - 1)
        x = round((out_w - line_w) / 2)
        y = top_y + i * line_h + stroke
        for text, acc, w in line:
            if acc:
                # Accent plate + dark text (approx the overlay's lime plate).
                plate = [x, y - pad // 2, x + w, y + ascent + descent + pad // 2]
                radius = max(3, round(size * 0.12))
                draw.rounded_rectangle(plate, radius=radius, fill=_ACCENT)
                draw.text((x + pad, y), text, font=font, fill=_DARK, anchor="la")
            else:
                draw.text((x, y), text, font=font, fill=_WHITE,
                          stroke_width=stroke, stroke_fill=_BLACK, anchor="la")
            x += w + space_w

    return img

# ADR 0014: Theme system and visual refresh

**Status:** Accepted
**Date:** 2026-09-13

## Context

v1.0 shipped one look: lime `#d4ff3a` on pure black `#0a0a0a`, small radii,
no light mode. Before the public launch the owner asked for a research-backed
pass on colour and theme. Five candidates were rendered on the real app
(current, refined lime, warm amber, violet, light) and compared side by side.

Findings that drove the decision: dark-mode guidance (Material, WCAG-oriented
guides) converges on graphite surfaces rather than pure black, "lighter on
top" elevation, and slightly desaturated accents to avoid vibration; the
lime is the product's identity and the new icon is built on it, so the
alternatives (amber, violet) traded brand for novelty.

## Decision

1. **Refined lime is the default dark theme.** Surfaces `#0c0c0d → #222226`,
   accent `#c9f542` (one notch below neon), radii 6/8/12/16.
2. **A light theme follows the OS** via `prefers-color-scheme`. Same tokens,
   lime desaturated to olive `#467a00` (5.1:1 as text on white; takes white
   text as a fill). No in-app toggle: the OS setting is the toggle.
3. **New tokens:** `--on-accent` (text on an accent fill; components no
   longer use `--bg-0` for that), `--accent-tint` / `--accent-tint-weak`
   (selection / hover washes), `--overlay`, `--shadow-lg`.
4. **Polish shipped with it:** transcript at 17px / 1.8, selection as a wash
   plus underline instead of a solid block, uniform 150 ms transitions,
   `prefers-reduced-motion` honoured, modals on `--shadow-lg`, video panel on
   the larger radius, recent-project cards with poster frames.
5. **The caption overlay is theme-independent** and uses literal colours,
   because it must match the burn-in renderer (`caption_render._ACCENT`)
   in both themes.

All colour is tokens: the only literals in component CSS are the caption
look and the video letterbox.

## Consequences

- Light theme is code-complete and rendered once via Playwright media
  emulation, not yet lived in. Expect small contrast fixes once used on a
  light-mode Mac for a day.
- Poster frames are generated lazily by the sidecar on first request
  (`GET /projects/{id}/thumbnail`), so pre-existing projects get one too and
  an ffmpeg failure is cosmetic. That lookup does not bump `last_opened_at`.
- Screenshots in docs and the README were taken on the dark theme.

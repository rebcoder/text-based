# ADR 0001: Plain CSS with custom tokens (no Tailwind for v1)

**Status:** Accepted
**Date:** 2026-05-03

## Context

PRD §6.1 originally listed "Tailwind CSS + custom tokens" as the styling layer. The pre-build mockup (separate document) was authored in plain CSS using design tokens and worked well. The owner is solo, learning Tauri and Python sidecars in parallel, and prefers to minimize the number of build tools and learning surfaces in v1.

## Decision

Use **plain CSS** with custom properties defined in [`design/tokens.css`](../../design/tokens.css). No Tailwind, no PostCSS plugins, no CSS-in-JS for v1.0.

The PRD §6.1 entry has been updated to match.

## Consequences

**Positive**
- Zero additional build configuration on top of Angular's default builder.
- No utility-class learning curve; readable by any web developer.
- Tokens centralized in one file — easy to audit and change.
- Matches the existing mockup verbatim.

**Negative**
- More verbose component stylesheets than equivalent Tailwind.
- No tree-shaking of unused styles beyond what Angular already does at component scope.

**Neutral**
- If we later need utilities (responsive grid, etc.), we can either author them in `tokens.css` as utility classes or revisit Tailwind in v1.x. Migration is one-way painful but not catastrophic.

## Alternatives considered

- **Tailwind CSS** — original PRD choice. Rejected for v1 because the marginal value over plain CSS + tokens does not justify the build/config overhead given solo timeline.
- **CSS Modules** — Angular component-scoped styles already give us scoping; adding modules buys little.
- **CSS-in-JS / Emotion** — runtime cost and complexity not worth it for a desktop app.

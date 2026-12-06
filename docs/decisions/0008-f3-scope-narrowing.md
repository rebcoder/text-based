# ADR 0008: F3 scope narrowed to detectable verbal tics

**Status:** Accepted
**Date:** 2026-06-18

## Context

F3 (filler detection) shipped code-complete with the spec's default list:
`um, uh, ah, er, hmm, like (comma-context), so (sentence-initial),
actually, basically, literally, you know, I mean`. Unit tests passed and
the UI worked. But the detection *rules* had never been ground-truthed
against real casual speech representative of the PRD §3 user persona —
only against a synthetic transcript whose punctuation we authored
ourselves, which is circular for exactly the assumptions most likely to
be wrong.

Three sample recordings (`test-1`, `test-2-casual`, `test-3-truly-
unscripted`) all came back as polished scripts with no natural
disfluency, so a fourth was recorded specifically to exercise the rules:
`test-4-scripted.mp4` — 20 deliberately-planted fillers across every
rule branch, plus one control negative (comparative "like magic").

## What validation discovered

Running F1 transcription + the detector on `test-4`, then reading every
word of the 154-word transcript and inspecting the raw punctuation:

1. **Whisper drops um/uh/ah/hmm entirely.** 7 planted, 0 in the
   transcript — not mis-transcribed, *absent*. Whisper is trained to
   produce clean transcripts and suppresses non-lexical disfluencies.
   No rule change can detect tokens that aren't in the input.

2. **Whisper barely punctuates casual speech.** 2 commas and 5 periods
   across 154 words. The comma-context rule for "like" caught **0 of 2**
   real filler "like"s (no commas to key on). The sentence-initial "so"
   rule caught **1 of 3** (Whisper dropped the preceding periods).

3. **The rules that don't depend on punctuation worked perfectly.**
   `you know` (2/2), `I mean` (2/2), and naive `actually`/`basically`/
   `literally` (4/4) — **8 of 8** caught. The comparative "like magic"
   control was correctly not flagged.

Tally: 20 planted → 9 caught. The 11 misses were all either tokens
Whisper deleted (7) or rules whose punctuation dependency Whisper didn't
satisfy (4). The working rules had 100% recall on what they target.

## Decision

Ship F3 v1.0 with **only the rules that fire reliably on real footage**:

- **Default list narrowed** to `["you know", "I mean", "actually",
  "basically", "literally"]`.
- **Removed** `um/uh/ah/er/hmm` (Whisper deletes them) and the
  `like`/`so` context rules (depend on punctuation Whisper doesn't emit).
  The context-matching helpers are deleted, not just disabled — dead
  code for rules we've decided don't work shouldn't linger.
- **Detection model simplified**: single words match naively wherever
  they appear; multi-word entries match as consecutive sequences. Users
  can still add custom words (including "um") via `settings.json` — a
  custom single word matches naively — but they're not on by default.
- **UI copy honest**: "Remove verbal tics (N)" not "Remove fillers (N)";
  modal subtitle names what's detected; a (?) tooltip explains that
  um/uh don't appear in the transcript and must be cut manually.

## What we deferred

**Audio-based disfluency detection** — catching the um/uh that never
reach Whisper's text — is a genuinely different feature requiring the
*audio* (VAD-gap analysis, energy profiling, or a purpose-built
disfluency model), not the transcript. Filed as a v1.x investigation,
not a v1.0 afternoon. Silence/pause tightening is a related candidate
for the same future effort.

## Consequences

- F3 detects ~45% of the disfluencies a human would flag, but **100% of
  what it claims to** — and the UI claims accurately. Honest partial
  value over a marquee feature that silently misses its headline case.
- The naive single words remain a false-positive surface (content uses
  of "actually" etc.); the review modal is the mitigation, and users can
  trim the list in settings.
- This is the feature-completion gate (CONTRIBUTING.md) working as designed:
  validation against real data revealed the spec assumed input the
  pipeline doesn't produce. We shipped what works.

## Alternatives considered

- **Loosen "like" to naive matching** — would catch the 2 filler "like"s
  but also flag comparative "like magic" and verb "liked"→"like"
  mis-transcriptions (2 true / 2 false on test-4). Rejected: trades
  precision for recall on a word that's content far more often than tic.
- **Keep um/uh in the list as aspirational** — rejected: listing
  undetectable words misleads anyone reading settings.json and inflates
  the "default list" with dead entries.

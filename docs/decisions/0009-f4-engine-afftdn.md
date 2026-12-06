# ADR 0009: F4 audio engine — ffmpeg afftdn, not Resemble Enhance

**Status:** Accepted
**Date:** 2026-06-22

## Context

PRD §F4 specs "Studio Sound" as **Resemble Enhance** running locally:
`POST /audio-enhance (Resemble Enhance)`, a ~500 MB model download on
first activation (F4.2), output `enhanced.wav`. Resemble Enhance is a
*generative* model — it denoises **and** de-reverbs, restores bandwidth,
and resynthesizes clarity. That's the "studio sound" the branding promises.

Before wiring it in, we evaluated it against real footage representative
of the PRD §3 persona (`test-2-casual`, `test-3-truly-unscripted`),
alongside two lighter alternatives: ffmpeg's built-in `afftdn` denoiser
and the DeepFilterNet3 standalone binary.

## What validation discovered

1. **Resemble is operationally impractical to bundle.** The eval install
   was a ~1.1 GB Python+torch venv + a ~500 MB git-lfs model clone
   (needs system `git-lfs`), and processing a single 60 s clip took
   **~20 minutes** on CPU. Stacking that second torch env next to the
   WhisperX env **filled the disk** mid-eval (ENOSPC, /tmp purged). As a
   *shipped* second Python runtime it adds ~1.6 GB to an installer already
   heavy from PyTorch. The generative quality may be the best of the three
   — but the install/runtime/disk cost is not v1.0-shippable.

2. **DeepFilterNet3 is light and fast** — a single 27 MB Rust binary
   (no torch, no Python), ~29× realtime (~2 s for the 60 s clip). The pip
   `deepfilternet` package *does* pull torch (its `df.enhance` imports it);
   the standalone release binary does not. A strong fallback.

3. **ffmpeg `afftdn` is free** — zero added dependency (ffmpeg is already
   in the stack for audio extraction), instant, and on real footage
   measured clean: no clipping introduced (flat factor 0), loudness
   preserved within ~0.4 dB RMS, no length drift. It is *noise reduction*,
   not generative enhancement — it attenuates steady background noise and
   does nothing for reverb, bandwidth, or clarity.

(Objective measurements + A/B/C audio samples: `samples/f4-audio-comparison/`.)

## Decision

Ship F4 v1.0 on **ffmpeg `afftdn`** with the exact filter the samples were
validated against: `afftdn=nr=12:nf=-25`.

- **Zero new dependency.** No model download (F4.2 becomes a no-op — there
  is nothing to fetch), no second runtime, no disk risk.
- **Honest copy, like F3 (ADR 0008).** The feature is presented as
  **"Reduce background noise,"** not "Studio Sound." We do not claim
  generative enhancement we don't perform. Overselling a denoiser as
  studio resynthesis is the same trap as calling tic-detection "filler
  removal."
- **Same feature shape preserved:** one-click toggle (F4.1), background
  job with progress/ETA (F4.3/F4.4), A/B Original-vs-Enhanced compare
  (F4.5), `enhanced.wav` saved separately with the original untouched
  (F4.6), disable → export uses original (F4.7), per-project persistence
  (F4.8).

## What we deferred

- **DeepFilterNet3 as a quality upgrade.** If afftdn proves too weak on
  real user footage, the standalone Rust binary is the pre-vetted next
  step — same `enhanced.wav` contract, swap the subprocess. Filed as a
  v1.x toggle ("stronger noise reduction"), not v1.0.
- **Generative "studio sound"** (Resemble or similar de-reverb/clarity) —
  a genuinely different, heavyweight capability. Revisit only if users ask
  for more than noise reduction and we can afford the footprint.

## Consequences

- F4 does less than the PRD's generative "Studio Sound" promised, but
  **exactly what it now claims**, for free, with no install/disk cost —
  honest partial value over a marquee feature that can't ship.
- The `enhanced.wav` contract and the whole job/route/UI surface are
  engine-agnostic, so the deferred DeepFilterNet upgrade is a localized
  subprocess swap, not a re-architecture.
- This is the feature-completion gate (CONTRIBUTING.md) working as designed:
  validation against real data + real operational constraints revealed the
  spec assumed an engine the v1.0 install can't bear. We shipped what works.

## Alternatives considered

- **Bundle DeepFilterNet now instead of afftdn** — rejected for v1.0 only
  because afftdn is free and good enough to validate the feature end-to-end;
  if the listening test says afftdn is too weak, this is the ready upgrade,
  not a new investigation.
- **Keep Resemble as specced** — rejected: ~1.6 GB + ~20 min/clip + a
  second torch runtime is not shippable for a one-click consumer feature,
  and it demonstrably filled the dev disk.

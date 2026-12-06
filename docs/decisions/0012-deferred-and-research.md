# ADR 0012: Deferred infrastructure + research outcomes (v1.x)

**Status:** Accepted (as deferral decisions)
**Date:** 2026-07-22

What was explicitly deferred, and why, so a future reader doesn't re-litigate
it. None of the below is on the critical path for a dev launch. Nothing here
is implemented in the shipped code; the research items are decisions, not
features.

## Deferred infrastructure (build fully later — not needed for dev launch)

### B1 — Auto-updater client scaffolding
`tauri-plugin-updater` + a check-on-startup gated behind `updates_enabled:
false`. Deferred per user direction ("safely defer anything unnecessary for
dev launch"). When built: gate off by default, assert **zero** network calls
when disabled (don't just read the code), test against a **local mock**
manifest server only, never a real endpoint. No update manifest infra exists
yet, so it would be inert regardless.

### B2 — Telemetry opt-in scaffolding
Two toggles (crash reports, usage analytics), both default **off**; a
local-only `[would send: {event}]` debug log with an enforced **allowlist**
of event names + numeric/boolean fields (no free-text ever loggable — video
content/filenames/paths must never be includable, enforced in code, tested by
attempting a disallowed field). Deferred per user direction. Local-first
product with no collection endpoint — nothing to send.

### Item 4 — DeepFilterNet as a second audio-enhance engine
F4 shipped `afftdn` and confirmed it good enough by ear (ADR 0009).
DeepFilterNet was to be added as a **second, off-by-default, CLI-only**
engine (`--engine deepfilternet`) for future A/B evaluation — NOT a swap,
nothing about F4's verified behavior changes. Deferred as evaluation
infrastructure, not a shipped feature (backend-only, not exposed in the UI).

**Health-check: PASS (verified 2026-07-22).** The pre-installed
`~/.cache/f4-df-venv/deep-filter` still works: `deep_filter 0.5.6`, arm64
Mach-O, runs `--version`/`--help`, and processed a 3 s noisy 48 kHz mono WAV
in ~0.2 s (~15× realtime) producing a valid distinct output (RMS −96 % on a
synthetic tone+noise mix). So the "deps may have drifted" risk is cleared —
the integration is viable whenever it's picked up. Note the −96 % RMS proves
only that the pipeline runs and removes energy, **not** that it sounds
better than afftdn; which engine is cleaner remains an **ears** question
(F4's precedent), so a real A/B on `test-4-scripted.mp4` still needs the
human. The wiring (add an `engine` param to `enhance_audio`, extract WAV →
`deep-filter` → length-correct/mux, `--engine` CLI flag) was not built this
session — not needed for dev launch.

**Update — the "ears question" is now partly automatable (DNSMOS).** The A/B
no longer has to be *purely* ears. `services/audio_quality.py` +
`cli/audio_eval.py` score any clip with **DNSMOS** (ITU-T P.835, a
no-reference perceptual MOS predictor — a small ONNX model via torchmetrics,
already in the venv): SIG (speech), BAK (background-noise), OVRL. Reference
metrics (PESQ/STOI/SI-SDR) don't apply — TextBased has no clean reference for
real recordings — which is exactly why a *no-reference* metric is the right
tool. Proven on the real afftdn output: BAK **+0.29** (noise audibly reduced),
SIG −0.14 (afftdn's known slight voice-softening), OVRL ≈flat — the F4 "good
enough, slightly soft" verdict, now as numbers. So the DeepFilterNet A/B
becomes: run both engines, `python -m sidecar.cli.audio_eval ab …`, and DNSMOS
is the objective tie-breaker (BAK for quietness, SIG for voice). It *predicts*
MOS, though — not ground truth — so the winner still gets a final listen. An
integration test (`tests/test_audio_quality.py`) guards the core property:
afftdn on noisy speech must raise BAK. Eval-only deps (librosa/soundfile) live
in requirements-dev.txt; nothing ships.

## Research outcomes (Group C + follow-ups) — decisions, no code shipped

### C1 — Speaker diarization licensing re-check
**Outcome: still correctly deferred, but the stated reason is now stale.**
PRD §7 defers diarization on "Pyannote license complexity." As of 2026-07,
that rationale is outdated: `pyannote/speaker-diarization-community-1` (with
pyannote.audio 4.0) is **CC-BY-4.0** — commercial use + redistribution with
attribution, so TextBased could accept the one-time HF gate as the developer
and bundle weights so end users need no token. Permissive CPU-fast
alternatives also matured (senko/CAM++ CoreML, Silero+WeSpeaker ONNX, all
MIT/Apache). **The real reason to defer is now purely product:** the primary
persona is a *solo* talking-head creator with no second speaker. Diarization
only serves the secondary podcaster/guest-interview persona, which sits
behind everything serving the primary user. Recommend updating PRD §7's
reason column at v1.1 planning. Do NOT implement now. (Full findings +
alternatives table archived in the session's research notes.)

### C2 — Audio-based disfluency detection (um/uh/ah/hmm)
**Outcome: viable enough to justify a time-boxed 1–2 day spike; do NOT build
the production pipeline first.** The stars align unusually well: every
dependency is already installed (torch/torchaudio/silero-vad bundled in
faster-whisper), an off-the-shelf **Apache-2.0** frame-level filled-pause
model exists (`classla/wav2vecbert2-filledPause`), and the ground truth is
already in the repo — `samples/test-4-scripted.mp4` has **7 deliberately
planted** um/uh/ah/hmm from the F3 saga, with `test-1/2/3` as a
false-positive control. Approach: frame classifier as the detector, the
transcript inter-word gap as the FP filter, emit `fillers.json` v2 with an
audio-source match (no `word_ids`, an `anchor_word_id` for placement).
Suggested gate: ≥6/7 recall on test-4 with ≤2 FP/min and ~zero FP on
test-1/2/3. **If the Slavic-tuned model doesn't transfer to (Indian)
English** — the likeliest failure — stop and call it not-worth-it: the
remaining paths (train your own on data that doesn't exist, re-implement
AGPL/NC techniques) cost weeks-to-open-ended, wrong for a solo dev when the
manual-cut workaround exists. **Does NOT solve "like"/"so"** — those are
present-in-text disambiguation problems, a genuinely different failure mode;
one cheap free idea fell out though (reformulate "sentence-initial so" as
"so preceded by a ≥300 ms gap" using timestamps we already have — a half-day
transcript-side experiment, filed separately). Licenses to avoid in shipped
code: CrisperWhisper (CC-BY-NC), whisper-timestamped (AGPL), TEN VAD
(restrictive), SEP-28k derivatives (NC).

### Sarvam / Indic ASR (follow-up to A1 Hindi quality)
**Outcome: adopt an open Indic Whisper fine-tune locally; do NOT use Sarvam
cloud as the default.** Sarvam's Saarika/Saaras are **API-only** (no HF
weights) — sending user audio to their cloud violates TextBased's local-first
non-goal, so Sarvam could only ever be an explicit off-by-default opt-in.
Their `verbatim` mode is notable as the one surveyed ASR that *preserves
fillers* (relevant to A2's constraint), but it's cloud-only. The actionable
local path: **`vasista22/whisper-hindi-medium`** (Apache-2.0, Fleurs WER
~6.8 vs vanilla medium's low-teens, **same ~769M footprint**), convertible to
CTranslate2/faster-whisper (proven — an int8 build exists) and **drop-in to
the existing WhisperX pipeline with the word-alignment path untouched**
(WhisperX aligns with a separate Hindi wav2vec2 model regardless of the
transcriber). Caveats to ground-truth first: these are Devanagari-output
Hindi-centric models — heavy Hinglish code-switching may transcribe worse
than Sarvam's code-mix-trained models, and they won't emit romanized output.
Deferred: needs a per-language model switch + real-Hindi validation.

## UI/UX audit — deferred polish (fixed the launch blocker + cheap wins this session)

Full audit + 20 screenshots archived (`scratchpad/uiux-audit/AUDIT.md`).
**Applied this session:** B1 transcript spaces (launch blocker — Angular
`preserveWhitespaces` stripped the `.word-gap` space, collapsing prose and
breaking words mid-line; fixed with `&ngsp;` + an e2e regression assertion),
M2 `--text-3` contrast lift (#6b6b6b→#8f8f8f, was failing WCAG AA), M3 global
lime `:focus-visible` ring, M4 visible word hover, M5 tics/fillers copy
unification + dropped model-speak confidence/centiseconds from the review
modal.

**Deferred (design work, not launch-blocking):**
- **M1 — bundle brand fonts.** Fraunces/Geist/JetBrains Mono are never
  `@font-face`'d; the dev machine only renders them because they're installed
  locally. Customers get system fallbacks. Ship woff2 subsets self-hosted
  (consistent with the no-network promise); verify the F6 burn-in renderer
  resolves the same faces. **Highest-value deferred item.**
- **M6 — export destination folder isn't validated until submit** (empty
  filename just dims the button silently). Validate folder-exists on blur;
  reuse the sanitized-note slot for the disabled reason.
- **M7 — emoji icon system.** Replace 🔉/🔊/▶/↶/↗ etc. with an inline-SVG set
  using `currentColor` (consistent weight, identical on macOS/Windows, lime
  active states). Biggest "indie-rough vs polished" screenshot tell.
- **P1–P10** — transcript measure cap (~72ch), search-bar width + native ×
  duplication, recent-project disambiguation (surface duration/thumbnail),
  chapter auto-title cleanup, "en"→"English" in meta, Hinglish hint at the
  language dropdown, caption edit/reset affordance hints, transport fallback
  to transcript duration when video metadata missing, treat unknown source
  height as 4K-disabled, "Change" link on the export caption-mode summary row.

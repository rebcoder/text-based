# ADR 0010: F6 export — single-pass filter_complex + Pillow caption burn-in

**Status:** Accepted
**Date:** 2026-07-02

## Context

F6 composes a final MP4 from a project's cuts + audio choice + captions. Two
pipeline decisions had to be made, and the second one was forced by the local
ffmpeg build.

## Decision 1 — single-pass `filter_complex` (Option 1)

Per the build plan, we attempt a single ffmpeg pass. The graph:

    [0:v] split → trim per KeepRange → concat            → [vcat]
    [aud] asplit → atrim per KeepRange → concat          → [acat]
    [vcat] crop (aspect) → scale (resolution) → overlay  → [vout]

`aud` is the source audio or `enhanced.wav` (F4). **Video and audio are
trimmed at the identical KeepRange boundaries**, so they stay in sync after
concat (`setpts`/`asetpts` reset each segment to 0). Cut removal is exact
because KeepRanges are the arithmetic inverse of the merged cut ranges,
tested hard in `test_export_service.py`.

Validated on a real 1080p / 62s project with 2 cuts: output 50.35s (exactly
source − 12.0s cut), **~10–14× realtime** on CPU (far under the 1.5× target),
A/V within ~50ms at the tail (video trim-to-frame snapping).

**Filter count scales with cut count** (≈2 filters per keep-range). For the
cut counts real projects produce this is fine. If a project ever has so many
cuts that the graph becomes unwieldy or artifacts appear, fall back to
multi-pass (intermediate segment files) — not needed so far.

## Decision 2 — caption burn-in via Pillow PNGs + `overlay` (NOT libass)

**The target machine's ffmpeg (Homebrew 8.1.2) was built without libass /
libfreetype** — it has **no `subtitles`, `ass`, or `drawtext` filter at all**
(`ffmpeg -h filter=ass` → "Unknown filter"). So ffmpeg literally cannot render
text. The initial ASS-file approach was dead on arrival here.

Instead we **render each caption to a transparent PNG with Pillow**
(`caption_render.py`) and composite a timed **caption track** — a concat-demuxer
playlist of those PNGs (each shown for its output-timeline span, transparent
gaps between) — with the plain `overlay` filter, which this build *does* have.

Why this over "just install a libass ffmpeg":
- **Robust**: burn-in works on *any* ffmpeg build. Depending on the user's
  ffmpeg having libass is fragile — this one didn't.
- **No new dependency**: Pillow is already in the venv (via torchvision);
  `overlay` is already present.
- **Pixel-exact F5 fidelity**: full control over the accent plate, stroke,
  casing, and bottom-% position — the burn-in matches the in-app overlay,
  which ASS `force_style` could only approximate.

Trade-off: fonts. The app's Geist/Fraunces/JetBrains aren't installed as TTFs,
so the renderer falls back to macOS system equivalents (Arial Bold / Georgia
Italic / Menlo) that preserve the sans/serif/mono distinction. Documented.

Rejected alternative: one `overlay` **per caption** with `enable='between(...)'`
— filter explosion (a 30-caption project → 30 overlays). The concat track is a
single overlay regardless of caption count.

## Consequences

- Burn-in is self-contained and ffmpeg-build-agnostic; the SRT sidecar path
  (`burn_in` off) is unaffected (plain text file, no filters).
- Timestamps for both burn-in and SRT are mapped through the KeepRanges onto
  the output timeline (a caption after a cut shifts earlier — trip-up #4).
- The whole export writes to a `.part` temp then renames on success, so a
  cancel or crash never leaves a half-written MP4.

## Decision 3 — the `encoder` metadata tag can't say "TextBased"

Build spec 4c asked for `encoder = "TextBased"`. libavformat's MP4 muxer
**unconditionally** overwrites the container-level `encoder` tag with its own
`Lavf<version>` string — verified: `-metadata encoder=TextBased` and
`-movflags use_metadata_tags` both lose the value. So the app identity rides
in the `comment` tag (`"Exported with TextBased"`) instead; `title` (project
name) is honored normally, and `-map_metadata -1` still strips all source
metadata first. Documented so a future reader doesn't "fix" the encoder tag
and watch it silently revert.

## Phase 2-4 status (2026-07-22)

Shipped and self-verified (code-complete, pending human watch of a real MP4):

- **Phase 2** — `POST /jobs/export` (route mirrors F1/F4; GET/DELETE reused).
  `write_srt` derives from `captions.json.burn_in` via
  `export.derive_write_srt` (single source of truth — the CLI calls the same
  function). output_path validation chain: non-empty → no `..` → `.mp4` only
  → not a symlink → home-scope → parent exists+writable. 409 for an existing
  file (unless `force:true`) and for concurrency (one export per project, max
  2 sidecar-wide, tracked in a module `_active_exports` dict). 4K rejected
  synchronously below a 1440p source.
- **Phase 3/4** — Angular `export-modal` (configure → overwrite? → running →
  success | error), folder picker via `plugin-dialog`, Reveal-in-Finder /
  Open-file via the newly-added `tauri-plugin-opener` (Cargo + lib.rs +
  `opener:allow-reveal-item-in-dir` / scoped `opener:allow-open-path`), live
  size estimate, filename sanitization preview, chapters section (see ADR
  0011). SRT sidecar timestamps on the output timeline.
- **Self-verification battery** (`scratchpad`, real ffmpeg on the real
  Horizontal-1080p.mp4, 3 cuts + accepted filler + enhanced.wav + highlight
  burn-in): 30/30 measurable checks pass — audio duration sample-accurate to
  the KeepRange math, video within 1 frame/keep, resolution/aspect matrix,
  4K gate, SRT well-formed + on the output timeline, enhanced-audio-used
  proven by cross-correlation (0.9999 vs 0.11), faststart, clean full decode,
  ~10x realtime, cancellation leaves zero orphans / zero partials, two
  concurrent exports succeed, spaces-in-path. A separate 2-hour export lands
  at exactly 7200.0s. 31 Playwright scenarios green (real end-to-end exports
  through the modal).

## Adversarial-review fixes (2026-07-22)

An adversarial review pass (fan-out reviewers + independent refutation)
surfaced these, all fixed with regression tests:

- **Corrupt/non-dict `captions.json` aborted the whole export.** An optional
  sidecar took down the headline deliverable — `_read_json` only used its
  default for a *missing* file, and `derive_write_srt` `.get()`-ed a possibly
  non-dict. Fixed: both fall back to the default on corrupt/non-dict, matching
  the F5 readers (an optional sidecar never fails an export).
- **Case-/Unicode-variant output paths bypassed the same-output 409.** On
  case-insensitive APFS, `final.mp4` and `Final.mp4` are one file, so two
  concurrent exports could share a `.part` and corrupt each other. Fixed: the
  concurrency guard compares an NFC+casefold key (over-matches safely).
- **stderr pipe could deadlock a noisy ffmpeg run.** Only stdout was drained
  during the encode; a full stderr buffer would block ffmpeg. Fixed: stderr
  is now drained concurrently.
- **Stale `.srt` sidecar** left next to a re-export that switched to burn-in.
  Fixed: a leftover `<output>.srt` is removed when not writing SRT.
- **4K gate 500'd** on a missing ffprobe (caught only `ExportRejected`).
  Fixed: broadened to a clean 400.
- **UI:** the Export / "Yes, overwrite" buttons stayed enabled during the
  in-flight POST (double-click → spurious concurrency-409 error) — fixed with
  a `submitting` guard; the overwrite prompt is now detected by the
  unambiguous `force=true` hint, not the substring "already exists"; a
  clipboard failure no longer replaces (strands) the whole chapters section;
  a debounced chapter-title save no longer clobbers in-flight keystrokes; and
  Reveal/Open failures surface an inline message instead of failing silently.

Refuted (correctly no-ops): a claimed `_active_exports` leak on
`create_task` failure (the only trigger, loop teardown, also discards the
dict), a relative-manifest-path mismatch (writers always store absolute),
and an "open external-drive export" scope gap (the sidecar's own home-scope
check rejects out-of-home outputs before the button ever renders).

/**
 * Playwright globalSetup — prepares an isolated HOME on disk with one
 * pre-seeded .ccproj so the E2E tests don't need real transcription.
 *
 * We can't bring up a real Tauri WebView in Playwright (it tests
 * regular browsers), so the tests run against Angular's dev server with
 * `?port=<sidecar-port>`. The Angular SidecarService falls back to that
 * query-param when not inside Tauri (see ui/src/app/sidecar.service.ts).
 *
 * The sidecar itself is launched by `playwright.config.ts`'s webServer
 * with `HOME=<tmp>` so it sees our pre-seeded project + recent index
 * instead of the user's real `~/TextBased`.
 */
import * as fs from 'node:fs';
import * as path from 'node:path';

import { E2E_HOME, E2E_PROJECT_ID } from './e2e-fixtures';

/** Build a small transcript with predictable repeated words. We use
 * "the" five times so search-cycle tests can step through multiple
 * matches. Word boundaries are spaced 200ms so click-to-seek and
 * highlight tests behave deterministically. */
function buildFixtureTranscript(): unknown {
  const text = [
    'Today', 'I', 'want', 'to', 'show', 'you', 'the', 'editor.',
    'The', 'transcript', 'shows', 'the', 'words', 'with', 'timestamps.',
    'You', 'can', 'click', 'a', 'word', 'and', 'the', 'video', 'will', 'seek.',
    'You', 'can', 'also', 'select', 'and', 'cut', 'the', 'parts', 'you', 'do',
    'not', 'want.',
  ];
  const words = text.map((w, i) => ({
    text: w,
    start: +(i * 0.2).toFixed(3),
    end: +((i * 0.2) + 0.15).toFixed(3),
    confidence: 0.95,
  }));
  return {
    language: 'en',
    duration_seconds: +(text.length * 0.2).toFixed(3),
    words,
  };
}

export default async function globalSetup(): Promise<void> {
  // Reset the test HOME each run so tests start from a known state.
  fs.rmSync(E2E_HOME, { recursive: true, force: true });
  fs.mkdirSync(E2E_HOME, { recursive: true });

  // Sample video — copied (not hardlinked) so deleting the test HOME
  // never touches the original.
  const sampleSrc = path.resolve(__dirname, '..', 'samples', 'test-1.mp4');
  if (!fs.existsSync(sampleSrc)) {
    throw new Error(
      `Sample video missing: ${sampleSrc}. ` +
      `Drop a short MP4 there (see samples/README.md).`,
    );
  }
  const sampleDest = path.join(E2E_HOME, 'test-1.mp4');
  fs.copyFileSync(sampleSrc, sampleDest);

  // .ccproj layout — mirror what `create_project` would have written.
  const projDir = path.join(
    E2E_HOME, 'TextBased', 'Projects', `test-1-${E2E_PROJECT_ID}.ccproj`,
  );
  fs.mkdirSync(projDir, { recursive: true });
  fs.mkdirSync(path.join(projDir, 'thumbnails'), { recursive: true });

  const now = Date.now() / 1000;
  fs.writeFileSync(path.join(projDir, 'manifest.json'), JSON.stringify({
    version: 1,
    project_id: E2E_PROJECT_ID,
    video_path: sampleDest,
    created_at: now,
    updated_at: now,
  }, null, 2));

  fs.writeFileSync(path.join(projDir, 'transcript.json'),
    JSON.stringify(buildFixtureTranscript(), null, 2));

  fs.writeFileSync(path.join(projDir, 'edits.json'), JSON.stringify({
    version: 1,
    cuts: [],
    textOverrides: {},
  }, null, 2));

  // F3: pre-seed fillers.json. We don't actually run detection — we
  // just write three synthetic matches pointing at specific word
  // indices in the fixture transcript. This is enough to exercise the
  // toolbar button, modal, batched-undo, and rendering. Detection
  // logic itself is covered by `sidecar/tests/test_filler_detect.py`.
  //
  // Pointer fillers (indices in the 37-word fixture):
  //   word 1: "I"        → pretend it's "um"
  //   word 11: "the"     → pretend it's "the"
  //   words 21-22: "and the" → pretend it's "you know"
  fs.writeFileSync(path.join(projDir, 'fillers.json'), JSON.stringify({
    version: 1,
    detected_at: new Date(now * 1000).toISOString(),
    filler_list_used: ['um', 'uh', 'ah', 'er', 'hmm', 'like', 'so', 'you know', 'i mean'],
    matches: [
      {
        id: 'f-test-001', word_ids: [1], phrase: 'um',
        confidence: 0.9, start_ms: 200, end_ms: 350, accepted: null,
      },
      {
        id: 'f-test-002', word_ids: [11], phrase: 'uh',
        confidence: 0.9, start_ms: 2200, end_ms: 2350, accepted: null,
      },
      {
        id: 'f-test-003', word_ids: [21, 22], phrase: 'you know',
        confidence: 0.6, start_ms: 4200, end_ms: 4550, accepted: null,
      },
    ],
  }, null, 2));

  // Recent index — at the macOS app-support path. The sidecar's
  // `app_support_dir()` resolves this from HOME, so we mirror that.
  const appSupport = path.join(E2E_HOME, 'Library', 'Application Support', 'TextBased');
  fs.mkdirSync(appSupport, { recursive: true });
  fs.writeFileSync(path.join(appSupport, 'recent.json'), JSON.stringify([
    {
      project_id: E2E_PROJECT_ID,
      path: projDir,
      video_name: 'test-1.mp4',
      last_opened_at: now,
    },
  ], null, 2));
}

/**
 * F6 E2E suite — export modal flows, driven end-to-end against the REAL
 * sidecar: exports here run actual ffmpeg encodes of the fixture video
 * (cuts + burned captions included), so success assertions check the
 * real output file on disk, not a mock.
 *
 * What this suite covers:
 *   24  Export modal opens with summary, defaults, and size estimate
 *   25  Filename sanitization preview (spec 4e)
 *   26  Format options select + Esc dismisses in configure
 *   27  Full export happy path → running → success → file on disk
 *   28  Overwrite confirmation (409 → force) (spec 3f)
 *   29  Cancel mid-export → clean recovery, no partial files (spec 4)
 *   30  Chapters section: detect, edit title, copy YouTube text (v1.1 A3)
 *   31  Burn-in off → .srt sidecar written next to the MP4
 *
 * Not covered (Tauri-only): the folder picker dialog, Reveal in Finder,
 * Open file — those buttons are hidden in browser mode and stay on the
 * human in-Tauri checklist.
 */
import { test, expect, Page } from '@playwright/test';
import * as path from 'node:path';
import * as fs from 'node:fs';

import { E2E_HOME, E2E_PROJECT_ID, E2E_SIDECAR_PORT } from '../e2e-fixtures';

const APP_URL = `/?port=${E2E_SIDECAR_PORT}`;
const SCREENSHOTS = path.resolve(__dirname, '..', 'e2e-screenshots');

function projDir(): string {
  return path.join(E2E_HOME, 'TextBased', 'Projects', `test-1-${E2E_PROJECT_ID}.ccproj`);
}

function outPath(name: string): string {
  return path.join(E2E_HOME, name);
}

/** Fresh start: clear cuts/captions/chapters + any prior export outputs. */
function resetState(): void {
  fs.rmSync(path.join(projDir(), 'captions.json'), { force: true });
  fs.rmSync(path.join(projDir(), 'chapters.json'), { force: true });
  fs.writeFileSync(
    path.join(projDir(), 'edits.json'),
    JSON.stringify({ version: 1, cuts: [], textOverrides: {} }, null, 2),
  );
  for (const f of fs.readdirSync(E2E_HOME)) {
    if (f.startsWith('e2e-export')) fs.rmSync(path.join(E2E_HOME, f), { force: true });
  }
}

async function openProject(page: Page): Promise<void> {
  await page.locator('.recent-card').filter({ hasText: 'test-1.mp4' }).first().click();
  await expect(page.locator('[data-word-id="0"]')).toBeVisible();
}

async function openExportModal(page: Page): Promise<void> {
  await page.locator('.tool-btn.export-btn').click();
  await expect(page.locator('.export-dialog')).toBeVisible();
}

async function setFilename(page: Page, name: string): Promise<void> {
  await page.locator('#export-filename').fill(name);
}

/** Kick off the export and wait for the running state. */
async function startExport(page: Page): Promise<void> {
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/jobs/export') && r.status() === 202),
    page.locator('.footer-btn.primary', { hasText: 'Export' }).click(),
  ]);
  await expect(page.locator('.progress-track')).toBeVisible();
}

async function waitForSuccess(page: Page): Promise<void> {
  await expect(page.locator('.export-dialog h2', { hasText: 'Export complete' }))
    .toBeVisible({ timeout: 90_000 });
}

test.beforeEach(() => resetState());


// ---------------------------------------------------------------------------
// Scenario 24 — modal opens with summary + defaults
// ---------------------------------------------------------------------------

test('24: export modal shows summary, defaults, and a size estimate', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await openExportModal(page);

  // Summary rows: length / audio / captions.
  await expect(page.locator('.summary-row')).toHaveCount(3);
  await expect(page.locator('.export-summary')).toContainText('Audio');
  // Defaults: 1080p / Original / Standard selected.
  await expect(page.locator('.segment-btn.active', { hasText: '1080p' })).toBeVisible();
  await expect(page.locator('.segment-btn.active', { hasText: 'Original' })).toBeVisible();
  await expect(page.locator('.segment-btn.active', { hasText: 'Standard' })).toBeVisible();
  // Destination defaults: source folder + "<stem> (TextBased).mp4".
  await expect(page.locator('#export-folder')).toHaveValue(E2E_HOME);
  await expect(page.locator('#export-filename')).toHaveValue('test-1 (TextBased).mp4');
  // Live size estimate in the subtitle.
  await expect(page.locator('.modal-subtitle')).toContainText('≈');

  await page.locator('.export-dialog').screenshot({
    path: path.join(SCREENSHOTS, 'f6-modal-configure.png'),
  });
});


// ---------------------------------------------------------------------------
// Scenario 25 — filename sanitization (spec 4e)
// ---------------------------------------------------------------------------

test('25: unsafe filename characters are sanitized and previewed', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await openExportModal(page);

  await setFilename(page, 'my: weird? video');
  const note = page.locator('.sanitized-note');
  await expect(note).toBeVisible();
  await expect(note).toContainText('my_ weird_ video.mp4');
});


// ---------------------------------------------------------------------------
// Scenario 26 — option selection + Esc in configure
// ---------------------------------------------------------------------------

test('26: format options toggle and Escape dismisses while configuring', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await openExportModal(page);

  await page.locator('.segment-btn', { hasText: '720p' }).click();
  await expect(page.locator('.segment-btn.active', { hasText: '720p' })).toBeVisible();
  await page.locator('.segment-btn', { hasText: '9:16' }).click();
  await expect(page.locator('.segment-btn.active', { hasText: '9:16' })).toBeVisible();
  await page.locator('.segment-btn', { hasText: 'Web' }).click();
  await expect(page.locator('.segment-btn.active', { hasText: 'Web' })).toBeVisible();

  await page.keyboard.press('Escape');
  await expect(page.locator('.export-dialog')).toHaveCount(0);
});


// ---------------------------------------------------------------------------
// Scenario 27 — real export happy path (burn-in on by default)
// ---------------------------------------------------------------------------

test('27: export runs to success and writes the MP4', async ({ page }) => {
  test.setTimeout(150_000);
  await page.goto(APP_URL);
  await openProject(page);

  // Cut a few words first so the export exercises the cut pipeline.
  await page.locator('[data-word-id="8"]').click();
  await page.locator('[data-word-id="10"]').click({ modifiers: ['Shift'] });
  await page.keyboard.press('Delete');

  await openExportModal(page);
  await setFilename(page, 'e2e-export-a.mp4');
  await startExport(page);

  // Running state: progress line + cancel button, options gone.
  await expect(page.locator('.progress-line')).toBeVisible();
  await expect(page.locator('.footer-btn', { hasText: 'Cancel export' })).toBeVisible();
  await page.locator('.export-dialog').screenshot({
    path: path.join(SCREENSHOTS, 'f6-modal-running.png'),
  });

  await waitForSuccess(page);
  await page.locator('.export-dialog').screenshot({
    path: path.join(SCREENSHOTS, 'f6-modal-success.png'),
  });

  expect(fs.existsSync(outPath('e2e-export-a.mp4'))).toBe(true);
  expect(fs.statSync(outPath('e2e-export-a.mp4')).size).toBeGreaterThan(10_000);
  // No stray .part temp left behind.
  expect(fs.existsSync(outPath('e2e-export-a.mp4.part'))).toBe(false);

  // Done closes the modal.
  await page.locator('.footer-btn.primary', { hasText: 'Done' }).click();
  await expect(page.locator('.export-dialog')).toHaveCount(0);
});


// ---------------------------------------------------------------------------
// Scenario 28 — overwrite confirmation (spec 3f)
// ---------------------------------------------------------------------------

test('28: exporting onto an existing file asks, then overwrites with force', async ({ page }) => {
  test.setTimeout(150_000);
  fs.writeFileSync(outPath('e2e-export-b.mp4'), 'placeholder');

  await page.goto(APP_URL);
  await openProject(page);
  await openExportModal(page);
  await setFilename(page, 'e2e-export-b.mp4');

  // First attempt → 409 → inline overwrite prompt (NOT an error state).
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/jobs/export') && r.status() === 409),
    page.locator('.footer-btn.primary', { hasText: 'Export' }).click(),
  ]);
  await expect(page.locator('.export-dialog h2', { hasText: 'File already exists' })).toBeVisible();
  await expect(page.locator('.overwrite-question')).toContainText('Overwrite?');
  await page.locator('.export-dialog').screenshot({
    path: path.join(SCREENSHOTS, 'f6-modal-overwrite.png'),
  });

  // "No, go back" returns to the form.
  await page.locator('.footer-btn.ghost', { hasText: 'No, go back' }).click();
  await expect(page.locator('#export-filename')).toBeVisible();

  // Try again, confirm this time.
  await page.locator('.footer-btn.primary', { hasText: 'Export' }).click();
  await page.locator('.footer-btn.primary', { hasText: 'Yes, overwrite' }).click();
  await waitForSuccess(page);
  expect(fs.statSync(outPath('e2e-export-b.mp4')).size).toBeGreaterThan(10_000);
});


// ---------------------------------------------------------------------------
// Scenario 29 — cancel mid-export cleans up (spec acceptance #4)
// ---------------------------------------------------------------------------

test('29: cancelling mid-export recovers cleanly with no partial files', async ({ page }) => {
  test.setTimeout(60_000);
  await page.goto(APP_URL);
  await openProject(page);
  await openExportModal(page);
  await setFilename(page, 'e2e-export-c.mp4');
  await startExport(page);

  // Escape must NOT dismiss while running (spec 3b).
  await page.keyboard.press('Escape');
  await expect(page.locator('.export-dialog')).toBeVisible();

  await page.locator('.footer-btn', { hasText: 'Cancel export' }).click();
  // Poller observes 'cancelled' → back to the configure form with a note.
  await expect(page.locator('.cancel-note')).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('#export-filename')).toBeVisible();

  // Nothing half-written left on disk.
  expect(fs.existsSync(outPath('e2e-export-c.mp4'))).toBe(false);
  expect(fs.existsSync(outPath('e2e-export-c.mp4.part'))).toBe(false);
});


// ---------------------------------------------------------------------------
// Scenario 30 — chapters section (v1.1 A3)
// ---------------------------------------------------------------------------

test.use({ permissions: ['clipboard-read', 'clipboard-write'] });

test('30: chapters detect, titles edit, and YouTube text copies', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await openExportModal(page);

  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/chapters') && r.status() === 200),
    page.locator('.chapters-toggle').click(),
  ]);
  // Fixture has no >1.5s pauses → exactly the pinned 00:00 chapter.
  await expect(page.locator('.chapter-row')).toHaveCount(1);
  await expect(page.locator('.chapter-time').first()).toHaveText('00:00');
  await expect(page.locator('.chapters-note')).toContainText('at least 3');

  // Edit the title; debounced PUT persists it.
  await Promise.all([
    page.waitForResponse((r) =>
      r.url().includes('/chapters') && r.request().method() === 'PUT' && r.status() === 200),
    page.locator('.chapter-title-input').first().fill('Intro'),
  ]);

  await page.locator('.chapters-actions .tool-btn').click();
  await expect(page.locator('.chapters-actions .tool-btn')).toHaveText(/Copied/);
  const clipboard = await page.evaluate(() => navigator.clipboard.readText());
  expect(clipboard).toBe('00:00 Intro');

  await page.locator('.export-dialog').screenshot({
    path: path.join(SCREENSHOTS, 'f6-modal-chapters.png'),
  });
});


// ---------------------------------------------------------------------------
// Scenario 31 — burn-in off → SRT sidecar (spec acceptance #2)
// ---------------------------------------------------------------------------

test('31: with burn-in off the export writes a matching .srt sidecar', async ({ page }) => {
  test.setTimeout(150_000);
  await page.goto(APP_URL);
  await openProject(page);

  // Generate captions + flip burn-in off through the F5 panel.
  await page.locator('.panel-tab', { hasText: 'Captions' }).click();
  await expect(page.locator('.style-grid')).toBeVisible();
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/captions/burn-in') && r.status() === 200),
    page.locator('.burn-toggle input').click(),
  ]);

  await openExportModal(page);
  // Summary reflects the SRT mode.
  await expect(page.locator('.export-summary')).toContainText('SRT sidecar');
  await setFilename(page, 'e2e-export-d.mp4');
  await startExport(page);
  await waitForSuccess(page);

  await expect(page.locator('.export-dialog')).toContainText('e2e-export-d.srt');
  const srt = fs.readFileSync(outPath('e2e-export-d.srt'), 'utf8');
  expect(srt.startsWith('1\n')).toBe(true);
  expect(srt).toMatch(/00:00:00,\d{3} --> /);
});

/**
 * F5 E2E suite — captions panel UI flows.
 *
 * Builds on the same pre-seeded test HOME as f2/f3/f4. The fixture's
 * 37-word transcript auto-generates captions on first open (write-on-GET).
 *
 * What this suite covers:
 *   17  Captions tab: 4 style cards + auto-generated segment list
 *   18  Selecting Editorial regenerates with longer (fewer) segments
 *   19  Editing a segment persists across reload
 *   20  Burn-in toggle persists across reload
 *   21  F2 Replace-All updates a caption segment's text (F5.5, client fold)
 *   22  Cutting transcript words regenerates captions excluding them (F5.6)
 *
 * Not covered (Tauri-only, like F4's audible A/B): the live VIDEO OVERLAY,
 * which is driven by video.currentTime — in browser mode the asset-protocol
 * <video> has no src to play. The overlay logic is unit-covered by the
 * activeOverlayWords computed; visual verification is the in-Tauri demo.
 */
import { test, expect, Page, Locator } from '@playwright/test';
import * as path from 'node:path';
import * as fs from 'node:fs';

import { E2E_HOME, E2E_PROJECT_ID, E2E_SIDECAR_PORT } from '../e2e-fixtures';

const APP_URL = `/?port=${E2E_SIDECAR_PORT}`;
const SCREENSHOTS = path.resolve(__dirname, '..', 'e2e-screenshots');

function projDir(): string {
  return path.join(E2E_HOME, 'TextBased', 'Projects', `test-1-${E2E_PROJECT_ID}.ccproj`);
}
function captionsJsonPath(): string { return path.join(projDir(), 'captions.json'); }
function editsJsonPath(): string { return path.join(projDir(), 'edits.json'); }

function readCaptions(): { style: string; burn_in: boolean; segments: any[] } {
  return JSON.parse(fs.readFileSync(captionsJsonPath(), 'utf8'));
}

/** Fresh start: drop captions (regenerated on next open) + clear cuts/overrides. */
function resetState(): void {
  fs.rmSync(captionsJsonPath(), { force: true });
  fs.writeFileSync(editsJsonPath(), JSON.stringify({ version: 1, cuts: [], textOverrides: {} }, null, 2));
}

function word(page: Page, index: number): Locator {
  return page.locator(`[data-word-id="${index}"]`);
}
function segRows(page: Page): Locator { return page.locator('.seg-row'); }

async function openProject(page: Page): Promise<void> {
  await page.locator('.recent-card').filter({ hasText: 'test-1.mp4' }).first().click();
  await expect(word(page, 0)).toBeVisible();
}

async function gotoCaptionsTab(page: Page): Promise<void> {
  await page.locator('.panel-tab', { hasText: 'Captions' }).click();
  await expect(page.locator('.style-grid')).toBeVisible();
}

test.beforeEach(() => resetState());


// ---------------------------------------------------------------------------
// Scenario 17 — panel structure
// ---------------------------------------------------------------------------

test('17: Captions tab shows 4 style cards and an auto-generated segment list', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await gotoCaptionsTab(page);

  await expect(page.locator('.style-card')).toHaveCount(4);
  await expect(page.locator('.style-card.selected')).toHaveText(/Default/);
  // Auto-generated from the 37-word transcript (no user action).
  expect(await segRows(page).count()).toBeGreaterThan(3);
});


// ---------------------------------------------------------------------------
// Scenario 18 — style change regenerates
// ---------------------------------------------------------------------------

test('18: selecting Editorial regenerates with fewer, longer segments', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await gotoCaptionsTab(page);

  const before = await segRows(page).count();
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/captions/style') && r.status() === 200),
    page.locator('.style-card', { hasText: 'Editorial' }).click(),
  ]);
  await expect(page.locator('.style-card.selected')).toHaveText(/Editorial/);
  // Editorial caps at 8 words vs Default's 4 → strictly fewer segments.
  expect(await segRows(page).count()).toBeLessThan(before);
  expect(readCaptions().style).toBe('editorial');
});


// ---------------------------------------------------------------------------
// Scenario 19 — segment edit persists
// ---------------------------------------------------------------------------

test('19: editing a segment persists across reload', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await gotoCaptionsTab(page);

  await segRows(page).first().dblclick();
  const input = page.locator('.cap-edit-input');
  await expect(input).toBeVisible();
  await input.fill('my custom caption');
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/captions') && r.request().method() === 'PUT' && r.status() === 200),
    input.press('Enter'),
  ]);
  await expect(segRows(page).first().locator('.seg-text')).toHaveText('my custom caption');

  // Reload → edit restored from captions.json.
  await page.reload();
  await openProject(page);
  await gotoCaptionsTab(page);
  await expect(segRows(page).first().locator('.seg-text')).toHaveText('my custom caption');
  // Reset icon present on the edited row.
  await expect(segRows(page).first().locator('.seg-reset')).toBeVisible();
});


// ---------------------------------------------------------------------------
// Scenario 20 — burn-in toggle persists
// ---------------------------------------------------------------------------

test('20: burn-in toggle persists across reload', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await gotoCaptionsTab(page);

  const toggle = page.locator('.burn-toggle input');
  await expect(toggle).toBeChecked();  // burn-in default on
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/captions/burn-in') && r.status() === 200),
    toggle.click(),
  ]);
  expect(readCaptions().burn_in).toBe(false);

  await page.reload();
  await openProject(page);
  await gotoCaptionsTab(page);
  await expect(page.locator('.burn-toggle input')).not.toBeChecked();
});


// ---------------------------------------------------------------------------
// Scenario 21 — F2 Replace-All updates captions (F5.5)
// ---------------------------------------------------------------------------

test('21: Replace-All in the transcript updates the caption text', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);

  // Replace every "the" with "BANANA" via F2's Cmd+H.
  await page.keyboard.press('Meta+h');
  await page.locator('.find-input').fill('the');
  await page.locator('.replace-input').fill('BANANA');
  await page.locator('.tool-btn.small', { hasText: 'Replace all' }).click();
  await page.keyboard.press('Escape');

  // Captions reflect the override immediately (client-side fold, no regen).
  await gotoCaptionsTab(page);
  await expect(page.locator('.seg-text', { hasText: 'BANANA' }).first()).toBeVisible();
});


// ---------------------------------------------------------------------------
// Scenario 22 — cuts excluded from captions (F5.6)
// ---------------------------------------------------------------------------

test('22: cutting transcript words regenerates captions without them', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);

  // Cut words 8..10 ("The transcript shows") — word 9 "transcript" is unique.
  await word(page, 8).click();
  await word(page, 10).click({ modifiers: ['Shift'] });
  await Promise.all([
    page.waitForResponse((r) => r.url().includes('/captions/regenerate') && r.status() === 200),
    page.keyboard.press('Delete'),
  ]);

  await gotoCaptionsTab(page);
  // No caption segment contains the cut word "transcript".
  await expect(page.locator('.seg-text', { hasText: 'transcript' })).toHaveCount(0);
});


// ---------------------------------------------------------------------------
// Scenario 23 — live overlay renders each style (visual)
// ---------------------------------------------------------------------------

test('23: caption overlay renders each style over the video', async ({ page }) => {
  await page.goto(APP_URL);
  await openProject(page);
  await gotoCaptionsTab(page);

  // The picker cards preview each style with REAL project text (F5 4e).
  await page.locator('.captions-panel').screenshot({
    path: path.join(SCREENSHOTS, 'f5-style-picker.png'),
  });

  // currentTime is 0 and the first segment starts at 0, so the overlay shows
  // the first caption without playback — enough to verify each style's look.
  const overlay = page.locator('.caption-overlay .caption-box');
  // Start from a non-default so every click is a real style change (the panel
  // only emits on change; project loads on 'default').
  for (const style of ['highlight', 'editorial', 'code', 'default'] as const) {
    await Promise.all([
      page.waitForResponse((r) => r.url().includes('/captions/style') && r.status() === 200),
      page.locator('.style-card', { hasText: new RegExp(style, 'i') }).click(),
    ]);
    await expect(overlay).toBeVisible();
    await page.locator('.video-wrap').screenshot({
      path: path.join(SCREENSHOTS, `f5-overlay-${style}.png`),
    });
  }
});

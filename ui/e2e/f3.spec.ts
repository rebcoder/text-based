/**
 * F3 E2E suite — filler detection UI flows.
 *
 * Builds on the same pre-seeded test HOME as f2.spec.ts. The fixture's
 * fillers.json has 3 synthetic matches (`accepted: null`), so the
 * editor's toolbar button starts at "Remove verbal tics (3)".
 *
 * What this suite covers:
 *   01  Filler toolbar button + wavy-underline marking visible
 *   02  Modal opens, lists pending fillers, Cancel closes with no change
 *   03  Remove-all → fillers become cuts, button hides, fillers.json
 *       on disk shows accepted=true for all
 *   04  Cmd+Z reverses the bulk removal: cuts gone, button reappears,
 *       fillers.json shows accepted=null again (filler-aware undo)
 *   05  Mixed accept/reject — one filler unchecked → that filler stays
 *       visually marked but accepted=false; next modal open shows only
 *       remaining pending matches
 *
 * Not covered (same constraints as F2 E2E):
 *   - Actual filler DETECTION on real speech (pure-logic pytest covers it)
 *   - Tauri-only flows (drag-drop import, video playback)
 */
import { test, expect, Page, Locator } from '@playwright/test';
import * as path from 'node:path';
import * as fs from 'node:fs';

import { E2E_HOME, E2E_PROJECT_ID, E2E_SIDECAR_PORT } from '../e2e-fixtures';

const APP_URL = `/?port=${E2E_SIDECAR_PORT}`;
const SCREENSHOTS = path.resolve(__dirname, '..', 'e2e-screenshots');


function fillersJsonPath(): string {
  return path.join(
    E2E_HOME, 'TextBased', 'Projects',
    `test-1-${E2E_PROJECT_ID}.ccproj`, 'fillers.json',
  );
}

function editsJsonPath(): string {
  return path.join(
    E2E_HOME, 'TextBased', 'Projects',
    `test-1-${E2E_PROJECT_ID}.ccproj`, 'edits.json',
  );
}

function readFillers(): { matches: { id: string; accepted: boolean | null }[] } {
  return JSON.parse(fs.readFileSync(fillersJsonPath(), 'utf8'));
}

function readEdits(): { cuts: any[] } {
  return JSON.parse(fs.readFileSync(editsJsonPath(), 'utf8'));
}

/** Reset both files to the pristine fixture so each test starts the same way. */
function resetProjectState(): void {
  // Re-run a tiny version of global-setup's filler seeding.
  const now = Date.now() / 1000;
  fs.writeFileSync(fillersJsonPath(), JSON.stringify({
    version: 1,
    detected_at: new Date(now * 1000).toISOString(),
    filler_list_used: ['um', 'uh', 'ah', 'er', 'hmm', 'like', 'so', 'you know', 'i mean'],
    matches: [
      { id: 'f-test-001', word_ids: [1], phrase: 'um', confidence: 0.9, start_ms: 200, end_ms: 350, accepted: null },
      { id: 'f-test-002', word_ids: [11], phrase: 'uh', confidence: 0.9, start_ms: 2200, end_ms: 2350, accepted: null },
      { id: 'f-test-003', word_ids: [21, 22], phrase: 'you know', confidence: 0.6, start_ms: 4200, end_ms: 4550, accepted: null },
    ],
  }, null, 2));
  fs.writeFileSync(editsJsonPath(), JSON.stringify({
    version: 1, cuts: [], textOverrides: {},
  }, null, 2));
}

function word(page: Page, index: number): Locator {
  return page.locator(`[data-word-id="${index}"]`);
}

async function waitForFillerSave(page: Page): Promise<void> {
  await page.waitForResponse(
    (resp) => resp.url().includes(`/projects/${E2E_PROJECT_ID}/fillers`) && resp.status() === 200,
    { timeout: 5_000 },
  );
}

async function openProjectFromRecent(page: Page): Promise<void> {
  await page.locator('.recent-card').filter({ hasText: 'test-1.mp4' }).first().click();
  await expect(word(page, 0)).toBeVisible();
}

test.beforeEach(() => resetProjectState());


// ---------------------------------------------------------------------------
// Scenario 08 — filler marking + toolbar button
// ---------------------------------------------------------------------------

test('08: filler button shows count, marked words have .filler class', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  const fillerBtn = page.locator('.filler-btn');
  await expect(fillerBtn).toBeVisible();
  await expect(fillerBtn).toContainText('Remove verbal tics (3)');

  // The seeded fillers point at words 1, 11, 21, 22 — verify the
  // `.filler` class is applied to each.
  for (const i of [1, 11, 21, 22]) {
    await expect(word(page, i)).toHaveClass(/filler/);
  }
  // Word 5 is NOT a filler — guard against the class being applied to
  // everything.
  await expect(word(page, 5)).not.toHaveClass(/filler/);

  await page.screenshot({ path: path.join(SCREENSHOTS, '08-fillers-marked.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 09 — modal opens, lists pending fillers, Cancel preserves state
// ---------------------------------------------------------------------------

test('09: filler modal opens, lists 3 pending fillers, Cancel makes no changes', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await page.locator('.filler-btn').click();
  await expect(page.locator('.modal-dialog')).toBeVisible();
  await expect(page.locator('#filler-modal-title')).toContainText('Review verbal tics');
  await expect(page.locator('.modal-subtitle')).toContainText('3 detected');

  // One row per pending filler.
  await expect(page.locator('.filler-row')).toHaveCount(3);
  // Default state: all checked → button label reads "Remove 3 verbal tics"
  // (UI/UX audit M5 — CTA copy unified with the "verbal tics" language).
  await expect(page.locator('.footer-btn.primary')).toContainText('Remove 3 verbal tics');

  await page.screenshot({ path: path.join(SCREENSHOTS, '09-modal-open.png'), fullPage: true });

  // Cancel — fillers.json on disk unchanged, button still shows.
  await page.locator('.footer-btn.ghost', { hasText: 'Cancel' }).click();
  await expect(page.locator('.modal-dialog')).not.toBeVisible();
  await expect(page.locator('.filler-btn')).toContainText('Remove verbal tics (3)');
  expect(readFillers().matches.every(m => m.accepted === null)).toBe(true);
});


// ---------------------------------------------------------------------------
// Scenario 10 — Remove all: 3 fillers → 3 cuts, button hides
// ---------------------------------------------------------------------------

test('10: Remove all creates cuts, hides button, persists accepted=true', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await page.locator('.filler-btn').click();
  await page.locator('.footer-btn.primary', { hasText: 'Remove 3 verbal tics' }).click();
  await waitForFillerSave(page);

  // The 4 filler-word indices are now cut.
  for (const i of [1, 11, 21, 22]) {
    await expect(word(page, i)).toHaveClass(/cut/);
  }
  // Button is hidden because pendingFillerCount === 0.
  await expect(page.locator('.filler-btn')).not.toBeVisible();

  // Persisted state: every filler accepted=true, 3 cuts written.
  const fillers = readFillers();
  expect(fillers.matches.every(m => m.accepted === true)).toBe(true);
  const edits = readEdits();
  expect(edits.cuts.length).toBe(3);
  expect(edits.cuts.every((c: { reason: string }) => c.reason === 'filler')).toBe(true);

  await page.screenshot({ path: path.join(SCREENSHOTS, '10-after-remove-all.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 11 — Cmd+Z restores cuts AND filler-pending state
// ---------------------------------------------------------------------------

test('11: Cmd+Z after Remove restores both the cuts and the filler counts', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await page.locator('.filler-btn').click();
  await page.locator('.footer-btn.primary').click();
  await waitForFillerSave(page);
  await expect(word(page, 1)).toHaveClass(/cut/);

  // Single Cmd+Z reverts the bulk-removal batch — cuts go away AND
  // accepted flags flip back to null. F3 Phase 3e behavior.
  await page.keyboard.press('Meta+z');
  await waitForFillerSave(page);

  await expect(word(page, 1)).not.toHaveClass(/cut/);
  await expect(page.locator('.filler-btn')).toBeVisible();
  await expect(page.locator('.filler-btn')).toContainText('Remove verbal tics (3)');

  const fillers = readFillers();
  expect(fillers.matches.every(m => m.accepted === null)).toBe(true);
  // edits.json is saved by a separate debounced PUT from fillers.json, so
  // poll rather than read once — a single sync read raced it under load.
  await expect.poll(() => readEdits().cuts.length).toBe(0);

  await page.screenshot({ path: path.join(SCREENSHOTS, '11-after-undo-removal.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 12 — mixed accept/reject: rejected fillers stay marked but
// don't reappear in the next modal
// ---------------------------------------------------------------------------

test('12: rejecting a filler leaves it marked but absent from next modal open', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await page.locator('.filler-btn').click();
  // Uncheck the first row (the "um" at word index 1).
  await page.locator('.filler-row').nth(0).locator('input[type="checkbox"]').uncheck();
  await expect(page.locator('.footer-btn.primary')).toContainText('Remove 2 verbal tics');

  await page.locator('.footer-btn.primary').click();
  await waitForFillerSave(page);

  // Word 1 (the rejected filler) is still .filler but NOT cut.
  await expect(word(page, 1)).toHaveClass(/filler/);
  await expect(word(page, 1)).not.toHaveClass(/cut/);
  // The other two fillers ARE cut.
  await expect(word(page, 11)).toHaveClass(/cut/);
  await expect(word(page, 21)).toHaveClass(/cut/);

  // Button is hidden — no more pending fillers.
  await expect(page.locator('.filler-btn')).not.toBeVisible();

  // Persistence: rejected filler has accepted=false; the others true.
  const fillers = readFillers();
  const byId = Object.fromEntries(fillers.matches.map(m => [m.id, m.accepted]));
  expect(byId['f-test-001']).toBe(false);
  expect(byId['f-test-002']).toBe(true);
  expect(byId['f-test-003']).toBe(true);

  await page.screenshot({ path: path.join(SCREENSHOTS, '12-mixed-accept-reject.png'), fullPage: true });
});

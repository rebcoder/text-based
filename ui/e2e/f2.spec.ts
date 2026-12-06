/**
 * F2 E2E suite — drives the Angular UI in Chromium against a fresh
 * sidecar pointed at a pre-seeded test HOME.
 *
 * Constraints (called out so the coverage is honest):
 *
 * - Drag-drop file import is a Tauri-only window event. Not covered.
 *   The "recent project click" path lands in the same editor state, so
 *   we exercise that instead.
 * - Video playback uses Tauri's asset:// protocol; in Chromium the
 *   <video> src is unreachable and the element stays in a non-loaded
 *   state. Tests don't attempt to play it. Playback sync + skip-on-cut
 *   were verified manually in the Tauri smoke runs.
 * - Tests use Shift+click to grow selection rather than mouse-drag.
 *   Both paths land in the same `selection` signal in the component;
 *   drag is harder to script deterministically across span boundaries.
 *
 * Each test ends with `page.screenshot()` so the e2e-results/ folder is
 * a visual log of the run.
 */
import { test, expect, Page, Locator } from '@playwright/test';
import * as path from 'node:path';
import * as fs from 'node:fs';

import { E2E_HOME, E2E_PROJECT_ID, E2E_SIDECAR_PORT } from '../e2e-fixtures';

const APP_URL = `/?port=${E2E_SIDECAR_PORT}`;

// ---------- helpers ----------

const SCREENSHOTS = path.resolve(__dirname, '..', 'e2e-screenshots');

/** Path on disk we monitor when asserting Phase 4 persistence. */
function editsJsonPath(): string {
  return path.join(
    E2E_HOME, 'TextBased', 'Projects',
    `test-1-${E2E_PROJECT_ID}.ccproj`, 'edits.json',
  );
}

function readEdits(): { cuts: any[]; textOverrides: Record<string, string> } {
  return JSON.parse(fs.readFileSync(editsJsonPath(), 'utf8'));
}

function resetEditsOnDisk(): void {
  fs.writeFileSync(editsJsonPath(), JSON.stringify({
    version: 1, cuts: [], textOverrides: {},
  }, null, 2));
}

/** Locate the .word span at a given transcript index. */
function word(page: Page, index: number): Locator {
  return page.locator(`[data-word-id="${index}"]`);
}

/** Wait for the last debounced /edits PUT to round-trip. */
async function waitForSave(page: Page): Promise<void> {
  await page.waitForResponse(
    (resp) => resp.url().includes(`/projects/${E2E_PROJECT_ID}/edits`) && resp.status() === 200,
    { timeout: 5_000 },
  );
}

async function openProjectFromRecent(page: Page): Promise<void> {
  // Recent card name is the video filename.
  await page.locator('.recent-card').filter({ hasText: 'test-1.mp4' }).first().click();
  // Wait for the editor to materialise — first .word span is good enough.
  await expect(word(page, 0)).toBeVisible();
}

test.beforeAll(() => {
  fs.mkdirSync(SCREENSHOTS, { recursive: true });
});

// Each test resets edits.json so we don't get cross-test contamination.
test.beforeEach(() => {
  resetEditsOnDisk();
});


// ---------------------------------------------------------------------------
// Scenario 01 — empty state shows the recent project
// ---------------------------------------------------------------------------

test('01: empty state lists the pre-seeded recent project', async ({ page }) => {
  await page.goto(APP_URL);

  // Drop zone is visible.
  await expect(page.locator('.drop-zone')).toBeVisible();
  await expect(page.locator('.drop-headline')).toContainText(/Drop a video here/);

  // Recent project is there.
  const card = page.locator('.recent-card').filter({ hasText: 'test-1.mp4' });
  await expect(card).toBeVisible();

  await page.screenshot({ path: path.join(SCREENSHOTS, '01-empty-state.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 02 — clicking recent loads the editor with transcript
// ---------------------------------------------------------------------------

test('02: clicking recent project opens editor with transcript words rendered', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  // First and last words from the fixture are present.
  await expect(word(page, 0)).toHaveText('Today');
  await expect(word(page, 36)).toHaveText('want.');

  // Regression (UI/UX audit B1): the transcript must read as prose with real
  // spaces between words. Angular's preserveWhitespaces strips a plain " "
  // text node, collapsing "Today I want" → "TodayIwant" and letting lines
  // break mid-word; the &ngsp; in .word-gap prevents that.
  const body = await page.locator('.transcript-body').innerText();
  expect(body).toContain('Today I want to show you');

  // Header stats render.
  await expect(page.locator('.editor-meta')).toContainText('37 words');

  await page.screenshot({ path: path.join(SCREENSHOTS, '02-editor-loaded.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 03 — selection + cut applies strikethrough and updates header
// ---------------------------------------------------------------------------

test('03: select range and press Delete → words cut, header shows cut duration', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  // Click word 6 ("the"), shift+click word 9 ("transcript") → selects 6..9.
  await word(page, 6).click();
  await word(page, 9).click({ modifiers: ['Shift'] });

  // Selected words show .selected class.
  await expect(word(page, 7)).toHaveClass(/selected/);
  await expect(word(page, 8)).toHaveClass(/selected/);

  await page.keyboard.press('Delete');

  // The four words are cut.
  for (const i of [6, 7, 8, 9]) {
    await expect(word(page, i)).toHaveClass(/cut/);
  }
  // Header gains a cut-duration stat.
  await expect(page.locator('.cut-stat')).toBeVisible();

  // Auto-save kicks in after 500ms; wait for the PUT round-trip.
  await waitForSave(page);
  expect(readEdits().cuts.length).toBe(1);

  await page.screenshot({ path: path.join(SCREENSHOTS, '03-cut-applied.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 04 — undo reverts the cut and disables the Undo button
// ---------------------------------------------------------------------------

test('04: Cmd+Z undoes the cut; button states flip; Cmd+Shift+Z redoes', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  // Set up a cut to undo.
  await word(page, 6).click();
  await word(page, 9).click({ modifiers: ['Shift'] });
  await page.keyboard.press('Delete');
  await waitForSave(page);
  await expect(word(page, 6)).toHaveClass(/cut/);

  // Undo button is now enabled, Redo is disabled.
  const undoBtn = page.locator('.tool-btn', { hasText: 'Undo' });
  const redoBtn = page.locator('.tool-btn', { hasText: 'Redo' });
  await expect(undoBtn).toBeEnabled();
  await expect(redoBtn).toBeDisabled();

  // Cmd+Z reverts.
  await page.keyboard.press('Meta+z');
  await waitForSave(page);
  await expect(word(page, 6)).not.toHaveClass(/cut/);
  expect(readEdits().cuts.length).toBe(0);
  await expect(undoBtn).toBeDisabled();
  await expect(redoBtn).toBeEnabled();

  await page.screenshot({ path: path.join(SCREENSHOTS, '04a-after-undo.png'), fullPage: true });

  // Cmd+Shift+Z reapplies.
  await page.keyboard.press('Meta+Shift+z');
  await waitForSave(page);
  await expect(word(page, 6)).toHaveClass(/cut/);
  expect(readEdits().cuts.length).toBe(1);

  await page.screenshot({ path: path.join(SCREENSHOTS, '04b-after-redo.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 05 — persistence: reload page restores cuts from disk
// ---------------------------------------------------------------------------

test('05: cut survives a page reload (Phase 4 persistence round-trip)', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  // Cut three words and wait for autosave.
  await word(page, 15).click();
  await word(page, 17).click({ modifiers: ['Shift'] });
  await page.keyboard.press('Delete');
  await waitForSave(page);
  expect(readEdits().cuts.length).toBe(1);

  // Reload the page. SidecarService re-fetches the project; the
  // initialEdits input hydrates the cuts signal.
  await page.reload();
  await openProjectFromRecent(page);

  // Cut is back from disk.
  await expect(word(page, 15)).toHaveClass(/cut/);
  await expect(word(page, 16)).toHaveClass(/cut/);
  await expect(word(page, 17)).toHaveClass(/cut/);

  await page.screenshot({ path: path.join(SCREENSHOTS, '05-persisted-after-reload.png'), fullPage: true });
});


// ---------------------------------------------------------------------------
// Scenario 06 — Cmd+F opens search, matches highlight, Enter cycles
// ---------------------------------------------------------------------------

test('06: Cmd+F search highlights all matches; Enter cycles next', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await page.keyboard.press('Meta+f');
  await expect(page.locator('.search-bar')).toBeVisible();

  // Type the query — case-insensitive substring "the" hits 5 words
  // (indices 6, 8, 11, 21, 31 in the fixture). `fill()` explicitly
  // focuses the input first, which dodges the rAF delay that
  // `openSearch()` uses for auto-focus.
  await page.locator('.find-input').fill('the');
  await expect(page.locator('.match-count')).toContainText(/of 5/);
  await expect(word(page, 6)).toHaveClass(/search-match/);
  await expect(word(page, 8)).toHaveClass(/search-match/);

  // Initial active match is the first one.
  await expect(word(page, 6)).toHaveClass(/search-match-active/);

  // Enter cycles to next.
  await page.keyboard.press('Enter');
  await expect(word(page, 8)).toHaveClass(/search-match-active/);

  await page.screenshot({ path: path.join(SCREENSHOTS, '06-search-cycle.png'), fullPage: true });

  // Escape closes.
  await page.keyboard.press('Escape');
  await expect(page.locator('.search-bar')).not.toBeVisible();
});


// ---------------------------------------------------------------------------
// Scenario 07 — Cmd+H replace-all is a single undo step
// ---------------------------------------------------------------------------

test('07: Cmd+H replace-all changes every match; one Cmd+Z reverts them all', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  // Capture original texts so we can assert revert at the end.
  const originalTexts = await Promise.all(
    [6, 8, 11, 21, 31].map((i) => word(page, i).innerText()),
  );

  await page.keyboard.press('Meta+h');
  await expect(page.locator('.search-bar')).toBeVisible();
  await expect(page.locator('.replace-input')).toBeVisible();

  // Type find query.
  await page.locator('.find-input').fill('the');
  await page.locator('.replace-input').fill('ZZZ');

  // Click Replace all.
  await page.locator('.tool-btn', { hasText: 'Replace all' }).click();
  await waitForSave(page);

  // All five matches now contain ZZZ (substring replace is
  // case-insensitive, so "The" → "ZZZ" too — F2 prompt 5a).
  await expect(word(page, 6)).toContainText('ZZZ');
  await expect(word(page, 8)).toContainText('ZZZ');
  await expect(word(page, 11)).toContainText('ZZZ');
  await expect(word(page, 21)).toContainText('ZZZ');
  await expect(word(page, 31)).toContainText('ZZZ');

  // Persisted on disk.
  const edits = readEdits();
  expect(Object.keys(edits.textOverrides).length).toBe(5);

  await page.screenshot({ path: path.join(SCREENSHOTS, '07a-replace-all.png'), fullPage: true });

  // Close search bar so subsequent Cmd+Z routes to the transcript undo
  // (we guard against transcript-undo while the find input is focused).
  await page.keyboard.press('Escape');

  // Single Cmd+Z reverts every replacement in one shot — the F2 5b
  // contract that Replace All produces ONE batched undo entry.
  await page.keyboard.press('Meta+z');
  await waitForSave(page);
  for (let i = 0; i < 5; i++) {
    const idx = [6, 8, 11, 21, 31][i];
    await expect(word(page, idx)).toHaveText(originalTexts[i]);
  }
  expect(Object.keys(readEdits().textOverrides).length).toBe(0);

  await page.screenshot({ path: path.join(SCREENSHOTS, '07b-replace-all-undone.png'), fullPage: true });
});

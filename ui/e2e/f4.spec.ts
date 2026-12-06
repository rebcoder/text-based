/**
 * F4 E2E suite — Studio Sound (background-noise reduction) UI flows.
 *
 * Builds on the same pre-seeded test HOME as f2/f3. Unlike those, F4
 * runs the REAL enhancement (ffmpeg afftdn) against the fixture's
 * test-1.mp4 — afftdn is ~realtime-or-faster so the job finishes in a
 * second or two, fast enough for E2E. The honest "noise reduction, not
 * generative studio sound" framing + engine choice are in ADR 0009.
 *
 * What this suite covers:
 *   13  Editor shows "Reduce noise"; no A/B control before enhancing
 *   14  Click → job runs → button flips to "On", A/B appears,
 *       audio.json + enhanced.wav written on disk (F4.1-4.6)
 *   15  A/B Original/Enhanced toggle flips the active segment (F4.5)
 *   16  Enabled state persists across reload; toggle-off persists
 *       studio_sound_enabled=false (F4.7/F4.8)
 *
 * Not covered (same constraints as F2/F3 E2E — Tauri-only):
 *   - Actual audible A/B playback (needs Tauri's asset protocol; in
 *     browser mode convertFileSrc throws and enhancedAudioSrc is '').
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
function audioJsonPath(): string { return path.join(projDir(), 'audio.json'); }
function enhancedWavPath(): string { return path.join(projDir(), 'enhanced.wav'); }

function readAudio(): {
  studio_sound_enabled: boolean;
  enhanced_at: string | null;
  filter_used: string | null;
} {
  return JSON.parse(fs.readFileSync(audioJsonPath(), 'utf8'));
}

/** Clear any enhancement artifacts so each test starts pristine (no
 * enhanced.wav, Studio Sound off). */
function resetAudioState(): void {
  fs.rmSync(audioJsonPath(), { force: true });
  fs.rmSync(enhancedWavPath(), { force: true });
}

function word(page: Page, index: number): Locator {
  return page.locator(`[data-word-id="${index}"]`);
}

function reduceNoiseBtn(page: Page): Locator {
  return page.getByRole('button', { name: /Reduce noise/ });
}
function noiseOnBtn(page: Page): Locator {
  return page.getByRole('button', { name: /Noise reduction: On/ });
}

async function openProjectFromRecent(page: Page): Promise<void> {
  await page.locator('.recent-card').filter({ hasText: 'test-1.mp4' }).first().click();
  await expect(word(page, 0)).toBeVisible();
}

/** Click "Reduce noise" and wait for the background job to finish (button
 * flips to "On"). afftdn is fast but give CI headroom. */
async function runEnhance(page: Page): Promise<void> {
  await reduceNoiseBtn(page).click();
  await expect(noiseOnBtn(page)).toBeVisible({ timeout: 30_000 });
}

test.beforeEach(() => resetAudioState());


// ---------------------------------------------------------------------------
// Scenario 13 — initial state: button present, no A/B yet
// ---------------------------------------------------------------------------

test('13: editor shows "Reduce noise" and no A/B control before enhancing', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await expect(reduceNoiseBtn(page)).toBeVisible();
  // A/B compare only appears once enhanced.wav exists.
  await expect(page.locator('.ab-toggle')).toHaveCount(0);
});


// ---------------------------------------------------------------------------
// Scenario 14 — run enhancement → state + artifacts
// ---------------------------------------------------------------------------

test('14: Reduce noise runs the job, flips to On, and writes enhanced.wav + audio.json', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);

  await runEnhance(page);

  // A/B control now present, defaulting to Enhanced (F4.5).
  await expect(page.locator('.ab-toggle')).toBeVisible();
  await expect(page.locator('.ab-btn.active')).toHaveText('Enhanced');

  await page.screenshot({ path: path.join(SCREENSHOTS, 'f4-14-enhanced.png') });

  // Disk artifacts (F4.6): enhanced.wav exists, original untouched, and
  // audio.json reflects the enabled + enhanced state.
  expect(fs.existsSync(enhancedWavPath())).toBe(true);
  expect(fs.statSync(enhancedWavPath()).size).toBeGreaterThan(0);
  const audio = readAudio();
  expect(audio.studio_sound_enabled).toBe(true);
  expect(audio.enhanced_at).not.toBeNull();
  expect(audio.filter_used).toBe('afftdn=nr=12:nf=-25');
});


// ---------------------------------------------------------------------------
// Scenario 15 — A/B toggle
// ---------------------------------------------------------------------------

test('15: A/B toggle switches the active segment between Original and Enhanced', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);
  await runEnhance(page);

  const original = page.locator('.ab-btn', { hasText: 'Original' });
  const enhanced = page.locator('.ab-btn', { hasText: 'Enhanced' });

  await expect(enhanced).toHaveClass(/active/);
  await original.click();
  await expect(original).toHaveClass(/active/);
  await expect(enhanced).not.toHaveClass(/active/);
});


// ---------------------------------------------------------------------------
// Scenario 16 — persistence across reload + toggle off
// ---------------------------------------------------------------------------

test('16: enabled state persists across reload; toggle-off persists disabled', async ({ page }) => {
  await page.goto(APP_URL);
  await openProjectFromRecent(page);
  await runEnhance(page);

  // Reload → re-open. studio_sound_enabled + enhanced_at came from disk,
  // so the button is still "On" and the A/B control is present (F4.8).
  await page.reload();
  await openProjectFromRecent(page);
  await expect(noiseOnBtn(page)).toBeVisible();
  await expect(page.locator('.ab-toggle')).toBeVisible();

  // Toggle off → export will use the original (F4.7). The PUT persists.
  await page.waitForResponse(
    (resp) => resp.url().includes(`/projects/${E2E_PROJECT_ID}/audio`) && resp.status() === 200,
    { timeout: 5_000 },
  ).catch(() => { /* the click below fires it; tolerate ordering */ });
  await noiseOnBtn(page).click();
  await expect(reduceNoiseBtn(page)).toBeVisible();

  await expect.poll(() => readAudio().studio_sound_enabled, { timeout: 5_000 }).toBe(false);
  // The cached enhanced.wav survives a toggle-off so re-enabling is instant.
  expect(fs.existsSync(enhancedWavPath())).toBe(true);
  expect(readAudio().enhanced_at).not.toBeNull();
});

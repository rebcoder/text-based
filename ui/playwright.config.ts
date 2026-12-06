import { defineConfig, devices } from '@playwright/test';

import { E2E_HOME, E2E_SIDECAR_PORT, REPO_ROOT } from './e2e-fixtures';

/**
 * Playwright config for the end-to-end suite.
 *
 * The tests can't drive Tauri's real WebView (Playwright targets
 * regular browsers), but they cover everything in the editor that's
 * pure DOM + signals + HTTP: selection, cuts, undo/redo, persistence
 * round-trip, search, and replace. Video playback + drag-drop file
 * import depend on Tauri's asset protocol and onDragDropEvent
 * respectively — those stay verified by the manual smoke tests.
 */
export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,           // sequential — shared sidecar + tmp HOME
  workers: 1,
  retries: 0,
  timeout: 30_000,
  reporter: [['list'], ['html', { outputFolder: 'e2e-report', open: 'never' }]],
  outputDir: 'e2e-results',
  globalSetup: require.resolve('./e2e-global-setup'),
  use: {
    // baseURL is the path-only origin; tests must pass the query
    // explicitly via `page.goto('/?port=<sidecar-port>')` because
    // URL("/") would otherwise strip the query string.
    baseURL: 'http://localhost:4200',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    viewport: { width: 1280, height: 800 },
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: [
    {
      // Angular dev server — serves the UI at :4200.
      command: 'npm run start -- --host 127.0.0.1',
      url: 'http://127.0.0.1:4200',
      reuseExistingServer: !process.env['CI'],
      cwd: __dirname,
      timeout: 120_000,
    },
    {
      // Sidecar — fresh process per run, points at our tmp HOME so it
      // sees the pre-seeded .ccproj. Run from repo root so the
      // `sidecar` package is importable (see docs/setup.md).
      command:
        `sidecar/.venv/bin/python -m sidecar.app.main --dev --port ${E2E_SIDECAR_PORT}`,
      url: `http://127.0.0.1:${E2E_SIDECAR_PORT}/health`,
      reuseExistingServer: false,
      cwd: REPO_ROOT,
      env: {
        HOME: E2E_HOME,
        XDG_DATA_HOME: `${E2E_HOME}/.local/share`,
      },
      timeout: 30_000,
    },
  ],
});

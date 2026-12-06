/**
 * E2E constants shared between `playwright.config.ts`, the global setup
 * script, and the spec files.
 *
 * This file lives OUTSIDE `e2e/` (the testDir) because Playwright
 * complains when a spec file imports from another spec-dir file that
 * the config also imports — it treats the entire chain as "config
 * files" and forbids `test.beforeAll` etc. in them. Hoisting constants
 * here keeps the spec files free of that constraint.
 */
import * as path from 'node:path';

export const E2E_HOME = '/tmp/textbased-e2e-home';
export const E2E_SIDECAR_PORT = 9876;
export const E2E_PROJECT_ID = 'e2etest1234ab';

export const REPO_ROOT = path.resolve(__dirname, '..');

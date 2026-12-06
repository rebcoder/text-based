# End-to-end suite (Playwright)

Browser-driven end-to-end tests for the editor: one spec per feature,
`f2.spec.ts` (transcript editing) through `f6.spec.ts` (export). First
time only: `npx playwright install chromium`.
Run from `ui/`:

```bash
npm run e2e                 # headless, list reporter + HTML report
npm run e2e:headed          # watch the browser drive it
npm run e2e:ui              # Playwright's interactive UI mode
```

The HTML report lands at `ui/e2e-report/index.html`. Per-test traces +
per-test screenshots-on-failure are under `ui/e2e-results/`. The
success-path screenshots (one per scenario) are written to
`ui/e2e-screenshots/`, which is gitignored and regenerated on every run.

## Architecture

- **`e2e-fixtures.ts`** (in `ui/`, NOT in `ui/e2e/`) — shared constants
  (`E2E_HOME`, `E2E_SIDECAR_PORT`, `E2E_PROJECT_ID`). Lives outside the
  testDir because Playwright refuses `test.beforeAll()` etc. in files
  the config imports, and the spec file needs the same constants.
- **`e2e-global-setup.ts`** (in `ui/`) — wiped + seeded test home with
  one `.ccproj` containing a hand-written 37-word transcript. Runs
  once before any spec.
- **`playwright.config.ts`** — spawns two `webServer`s: Angular dev
  server on `:4200` and the sidecar on `:9876` with `HOME` overridden
  to `/tmp/textbased-e2e-home`. Tests load
  `http://localhost:4200/?port=9876`; the Angular `SidecarService`
  falls back to that query-param when not running inside Tauri.
- **`e2e/f*.spec.ts`** — the scenarios, each ending in a screenshot. The
  tables below describe `f2.spec.ts`; the other specs document their own
  scenarios in their header comments.

## Constraints

What this suite can't cover (and how those things stay verified):

| Flow | Why it can't be covered here | Where it's verified |
|---|---|---|
| Drag-drop file import | Tauri-only window event | Manual smoke test (F1 demo) |
| Video playback + skip-on-cut | Uses Tauri's `asset://` protocol | Manual smoke test (F2 Phase 2) |
| Real drag-to-select across spans | Hard to script deterministically | Shift+click exercises the same `selection` signal |

## What it does cover (with one screenshot each)

| # | Scenario | What it proves |
|---|---|---|
| 01 | Empty state lists the recent project | EmptyStateComponent renders, ProjectService.listRecent works |
| 02 | Click recent → editor with 37 words | Project loading + transcript hydration |
| 03 | Shift+click range, press Delete | Selection model + cut application + autosave to `edits.json` |
| 04 | Cmd+Z reverts, Cmd+Shift+Z reapplies | Undo/redo + button enabled-state |
| 05 | Reload page, cut survives | F2 Phase 4 persistence round-trip |
| 06 | Cmd+F search, type "the", 5 matches | Search filter + match-count + cycle |
| 07 | Cmd+H replace-all, single Cmd+Z reverts all | Batched undo op for Replace All |

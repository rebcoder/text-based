# ADR 0013: Rename CleanCut → TextBased

**Status:** Accepted
**Date:** 2026-09-13

## Context

The product shipped through F1–F6 and v1.1 under the working name
**CleanCut**. Before the open-source / dev launch the owner chose the name
**TextBased** — it says what the app does (edit video by editing text) and
does not collide with the several existing "CleanCut" video tools.

Nothing has been signed, notarized or distributed yet (distribution is
deferred to the end-of-v1 checkpoint, see ADR 0012 and the PRD), so this is
the last cheap moment to change the bundle identifier. After the first
notarized build the identifier is effectively frozen.

## Decision

Rename everywhere in one pass. Every user-visible and machine-visible
identity string moves to the new name:

| Surface | Before | After |
|---|---|---|
| Display / window title / `productName` | CleanCut | TextBased |
| Bundle identifier | `com.rebcoder.cleancut` | `com.rebcoder.textbased` |
| Rust crate / lib | `cleancut` / `cleancut_lib` | `textbased` / `textbased_lib` |
| Sidecar external binary | `binaries/cleancut-sidecar` | `binaries/textbased-sidecar` |
| Python package (`pyproject`) / FastAPI title / `/health.service` | `cleancut-sidecar` | `textbased-sidecar` |
| Logger namespace | `cleancut.*` | `textbased.*` |
| CLI `prog` names | `cleancut-<tool>` | `textbased-<tool>` |
| Projects dir | `~/CleanCut/Projects` | `~/TextBased/Projects` |
| App-support dir (macOS) | `~/Library/Application Support/CleanCut` | `…/TextBased` |
| Export default filename | `<stem> (CleanCut).mp4` | `<stem> (TextBased).mp4` |
| MP4 `comment` metadata | `Exported with CleanCut` | `Exported with TextBased` |
| E2E fake HOME | `/tmp/cleancut-e2e-home` | `/tmp/textbased-e2e-home` |

Docs and ADRs were updated in place rather than left with the old name.
Historical accuracy lives in this ADR: anything dated before 2026-09-13 was
built as CleanCut.

### Data-dir migration

Renaming the data dirs would orphan every existing project (the owner's dev
machine had 15). `projects.migrate_legacy_dirs()` runs once at sidecar
startup:

1. `~/CleanCut` → `~/TextBased` **only if** the new dir does not exist.
2. Old app-support dir → new one, same rule.
3. `recent.json` entries whose old absolute path is gone and whose new path
   holds a `manifest.json` are rewritten, so the recent list survives.

Never merges, never deletes, idempotent, and any exception is logged and
swallowed — a migration problem must never stop the app from starting. Unit
tests cover move + rewrite, no-op when already migrated, fresh install, and
idempotency.

## Deliberately NOT changed (do with the repo rename, or never)

- **The repository name and the product-spec filename** kept the old
  working name at the time of this ADR. Both were renamed to TextBased on
  2026-12-06 (the repository is `rebcoder/text-based`).
- **`.ccproj` project extension** — "cc" no longer stands for anything, but
  changing it would break every existing project bundle and buys nothing
  functional. Keep it. If it is ever changed, do it with a migration like
  the one above and bump `MANIFEST_VERSION`.
- **Build artifacts** under `src-tauri/target/` still contain `cleancut*`
  files from previous builds. Harmless; `cargo clean` removes them.

## Consequences

- macOS treats `com.rebcoder.textbased` as a brand-new app: any per-app
  permission prompts (file access) will be asked again once. There is no
  WebView storage to lose (the UI uses no localStorage).
- The Tauri config is the only place the old identifier could have leaked
  into a signed build; it has not been signed, so no update-channel break.
- First launch after the rename moves the data dirs. If a user has BOTH
  `~/CleanCut` and `~/TextBased` (only possible by hand), the old one is
  left alone and the app uses the new one.

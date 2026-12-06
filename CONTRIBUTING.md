# Contributing to TextBased

Thanks for looking. This is a small project with one maintainer, so the
rules below exist to keep it shippable, not to gatekeep.

## Setup

```bash
git clone https://github.com/rebcoder/rebcoder-clean-cut.git
cd rebcoder-clean-cut
./scripts/dev.sh     # creates sidecar/.venv, installs UI deps, starts the app
```

Version pins and platform notes are in [docs/setup.md](docs/setup.md). Read
[docs/architecture.md](docs/architecture.md) once; it is short and explains
the three layers (Tauri shell, Angular UI, Python sidecar) and how they
talk.

## The one rule that matters

**A feature is not done until it works on real footage.**

Tests passing means the code matches the spec. It does not mean the feature
works on a real talking-head recording with room noise, an Indian-English
accent, and a speaker who says "matlab" every third sentence. Those are
separate claims and need separate evidence. Before you mark something done,
say in the PR:

1. what real footage it was tried on (roughly: length, language, recording
   conditions),
2. what you checked by watching or listening, not just by test count,
3. what is still unverified.

If there was no real-footage check, call it "code-complete, unvalidated".
That is a fine state to be in for a PR; it just has to be labelled.

The project has already scoped features *down* because of this rule (see
[ADR 0008](docs/decisions/0008-f3-scope-narrowing.md)). That is the rule
working, not failing.

## How we work

- **CLI before UI.** Every sidecar capability ships first as a script under
  `sidecar/cli/`, then gets wired to the UI. It keeps the backend testable
  without a window.
- **One feature at a time.** Finish and validate before starting the next.
- **Decisions get an ADR.** Anything non-trivial (a library, an approach, a
  scope change) gets a short file in `docs/decisions/`. Copy the shape of the
  existing ones.
- **No new dependency without a reason.** In the PR, state why, its license,
  and its size. Permissive licenses only (the app is GPL-3.0, but we still
  avoid pulling in copyleft that would surprise downstream users).
- **Errors are for users.** An error message says what happened and what to
  do next, never just "Failed to X".
- **Long operations are cancellable and show progress with an ETA.**
- **No `print` / `console.log` in committed code.** Use the loggers.
- **"PRD §…" in comments and ADRs** points at the internal product spec,
  which is not published. The ADRs carry the reasoning; if a reference
  leaves you guessing, open an issue and we will write the missing part down.
- **Naming:** `snake_case` Python, `camelCase` TypeScript, `PascalCase`
  Angular components, `kebab-case` files and folders.

## Tests

```bash
sidecar/.venv/bin/pip install -r sidecar/requirements-dev.txt   # once
sidecar/.venv/bin/python -m pytest -c sidecar/pytest.ini        # backend
cd ui && npx tsc --noEmit -p tsconfig.app.json                  # UI types
cd ui && npx playwright install chromium                        # once
cd ui && npx playwright test                                    # UI end to end (starts its own servers)
```

The backend suite needs no footage: where a test wants a video file and
`samples/test-1.mp4` is absent, it generates a two-second clip with ffmpeg.
Backend tests must be green before a PR. Playwright must be green if the UI
changed; it needs one real clip at `samples/test-1.mp4`, which is why CI
does not run it. Tests are for pure logic (cut arithmetic, filler detection,
transcript operations, export planning) and for the HTTP routes; we do not
unit-test Angular components, the Playwright suite covers the UI.

## Commits and PRs

Conventional-style subjects with the feature number when there is one:
`feat(F2): …`, `fix(export): …`, `docs: …`, `test(e2e): …`. One logical
change per PR. Fill in the PR template; the "tried on real footage" line is
the one we read first.

## What we would love help with

- Bug reports with a sidecar log and a description of the footage.
- Hindi and Hinglish validation: recordings you are allowed to share, or
  just your findings on your own footage.
- A Windows x64 build (the code is written for it, nobody has run it there yet).
- Caption font parity between the live preview and the burned-in output.

## What is out of scope

Cloud sync or any server component, real-time collaboration, mobile or web
versions, and feature parity with Descript. TextBased is deliberately narrow:
local, private, and good at one job.

## Code of conduct

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Be kind; assume good faith.

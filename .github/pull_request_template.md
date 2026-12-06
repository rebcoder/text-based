## What and why

<!-- One paragraph. Link the issue if there is one. -->

## How it was tested

- [ ] `sidecar/.venv/bin/python -m pytest -c sidecar/pytest.ini` green
- [ ] `cd ui && npx playwright test` green (if the UI changed)
- [ ] Tried on real footage, not just the test samples (say what footage, roughly)

## Checklist

- [ ] If this changes how F1–F6 behave, the README or the relevant ADR is updated
- [ ] If this makes a non-trivial technical decision, there is a new ADR in `docs/decisions/`
- [ ] No new dependency without stating why, its license, and its size
- [ ] Screenshots attached for UI changes

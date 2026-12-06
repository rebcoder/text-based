# Sidecar test suite

Pure-logic + HTTP-route tests for the Python sidecar. Run from the
repo root with the venv active:

```bash
sidecar/.venv/bin/python -m pytest -c sidecar/pytest.ini
```

Or, for a single file / single test:

```bash
sidecar/.venv/bin/python -m pytest -c sidecar/pytest.ini sidecar/tests/test_projects_service.py -k recent
```

## Coverage

| File | What it tests |
|---|---|
| `test_transcribe_service.py` | `_validate_input` (size, duration, extension, existence), `is_likely_hallucination` (phrase list, confidence thresholds) |
| `test_jobs.py` | `JobRegistry` (create/get/all/uniqueness), `Job.to_response`, state-machine constants |
| `test_projects_service.py` | `.ccproj` layout, `read_edits` / `write_edits` round-trip, recent-index management, filename sanitization, `project_to_response` shape |
| `test_routes_projects.py` | HTTP: `POST /projects` (validation chain), `GET /projects/{id}`, `GET /projects/recent`, `PUT /projects/{id}/edits` (atomicity, 404s) |
| `test_routes_transcribe.py` | HTTP: `POST/GET/DELETE /jobs/transcribe` (project_id resolution, cancellation state machine) with WhisperX mocked |
| `test_local_only.py` | The Origin and Host allowlists that keep web pages from driving the sidecar |
| `test_filler_detect.py`, `test_hindi_fillers.py`, `test_language_override.py` | Verbal-tic detection rules, the Hindi/Hinglish list, language selection |
| `test_audio_enhance_service.py`, `test_routes_audio_enhance.py`, `test_audio_quality.py` | Noise reduction, its job route, objective quality scoring (DNSMOS) |
| `test_captions_service.py`, `test_routes_captions.py`, `test_chapters.py` | Caption segmentation and styles, chapter detection |
| `test_export_service.py`, `test_routes_export.py` | Keep-range arithmetic, filtergraph, SRT timing; output-path validation, overwrite and concurrency rules |
| `test_settings.py`, `test_thumbnails.py` | User settings file, poster-frame thumbnails |

## Fixtures

Defined in `conftest.py`:

- **`tmp_home`** — temp `$HOME` for the test; ensures we never write into
  the real `~/TextBased/Projects` or app-support dir.
- **`fresh_registry`** — replaces the module-level `JobRegistry`
  singleton so tests don't see each other's jobs.
- **`client`** — FastAPI `TestClient` with both of the above applied.
- **`sample_mp4`** — a valid video under `tmp_home` so path validation
  passes: `samples/test-1.mp4` when it exists (it's gitignored, see
  `samples/README.md`), otherwise a two-second clip generated with ffmpeg.

## What's NOT here

- **Frontend unit tests.** The UI is covered end to end by the Playwright
  suite in `ui/e2e/`, not by component tests. The pure-logic frontend helpers
  (cut-range merging, undo/redo apply/reverse, search-match
  calculation) are tractable to extract and test later — see
  `ui/src/app/transcript-editor/transcript-editor.component.ts` for
  the targets if you want to pick this up.

- **WhisperX end-to-end.** Transcription itself is exercised by the
  `sidecar/cli/verify_whisperx.py` smoke script and the F1 manual
  demo — it's the heaviest possible test and doesn't earn its keep
  on every CI run.

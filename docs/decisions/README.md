# Architecture decision records

One short file per non-trivial decision: what was chosen, what was rejected,
and what it cost. They are written at the time of the decision and not
rewritten afterwards, so older ones describe the project as it was then
(including its working name, CleanCut). When a later ADR changes course it
says which earlier one it supersedes.

| # | Decision |
|---|---|
| [0001](0001-styling-plain-css.md) | Plain CSS with design tokens, no Tailwind |
| [0002](0002-tauri-2x-sidecar.md) | Tauri 2 and the sidecar binary naming contract |
| [0003](0003-port-handshake.md) | How the shell, UI and sidecar agree on a port |
| [0004](0004-sidecar-lifecycle.md) | Starting and stopping the sidecar |
| [0005](0005-whisperx-install.md) | The WhisperX stack and its version pins |
| [0006](0006-fs-capability-scope.md) | Filesystem permission scope |
| [0007](0007-process-cancellation-model.md) | Cancelling long jobs by killing a worker process |
| [0008](0008-f3-scope-narrowing.md) | Filler detection scoped down after real-footage validation |
| [0009](0009-f4-engine-afftdn.md) | FFmpeg afftdn for noise reduction instead of a generative model |
| [0010](0010-f6-ffmpeg-approach.md) | Single-pass export and PNG-overlay captions |
| [0011](0011-v1.1-language-fillers-chapters.md) | Language override, Hindi fillers, chapters |
| [0012](0012-deferred-and-research.md) | What was deferred, and why |
| [0013](0013-rename-textbased.md) | Rename from CleanCut to TextBased |
| [0014](0014-theme-and-visual-refresh.md) | Dark default theme, light theme via the OS |

References to "PRD §…" point at the internal product spec, which is not
published. Feature numbers map as follows: F1 import and transcription, F2
transcript editing, F3 verbal-tic removal, F4 noise reduction, F5 captions,
F6 export.

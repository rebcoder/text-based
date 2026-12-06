# Security policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's private
reporting instead: **Security → Report a vulnerability** on this repository.
You will get an acknowledgement within 7 days and a fix or a clear answer
within 30.

## Threat model, so you know what counts

TextBased is a local desktop app. The Python sidecar binds `127.0.0.1` on a
random port assigned by the Tauri shell and is never exposed to the network.
It accepts requests only from the app's own UI: any other `Origin`, or a
`Host` that is not loopback, is refused. There is no account, no server, no
telemetry. The only outbound connection is the one-time speech-model download
from Hugging Face on first transcription.

Things we consider security bugs:

- Any way for a web page (in any browser on the machine) to make the sidecar
  act or to read its responses.
- Path handling that lets a project file read or write outside the user's home
  directory (see ADR 0006 for the intended scope).
- Anything that sends footage, transcripts, or file paths off the machine.
- Command injection through file names or transcript text reaching FFmpeg.

Not a boundary: another program already running as the same user. It can read
the same files TextBased can, so the sidecar does not try to authenticate
local processes.

## Supported versions

Only the latest release and the current `main` branch receive fixes.

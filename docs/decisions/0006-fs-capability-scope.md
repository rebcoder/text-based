# ADR 0006: Tauri filesystem capability scope

**Status:** Accepted
**Date:** 2026-05-11

## Context

F1 needs the WebView to be able to (a) read file paths the user drag-and-drops,
(b) prompt for a video via the native file dialog as a fallback, and (c) read
the small `recent.json` index that lives in the app-support directory. F1
trip-up #8 in the F1 prompt specifically warns that paths crossing the
Tauri→Angular→sidecar boundary must be scoped — never trust a localhost HTTP
caller just because it's on 127.0.0.1.

Tauri 2.x exposes filesystem and dialog access through two plugins
(`tauri-plugin-fs`, `tauri-plugin-dialog`). Both refuse to do anything unless
the calling window has explicit permission grants in its
`capabilities/<id>.json` file. We need to decide what paths the WebView can
touch.

## Decision

Scope to **the user's home directory and platform-conventional content
folders only**, via the following allowlist in `capabilities/default.json`:

```json
{
  "permissions": [
    "core:default",
    "dialog:default",
    "fs:read-meta",
    {
      "identifier": "fs:scope",
      "allow": [
        { "path": "$HOME/**" },
        { "path": "$DOCUMENT/**" },
        { "path": "$DOWNLOAD/**" },
        { "path": "$DESKTOP/**" },
        { "path": "$VIDEO/**" },
        { "path": "$APPDATA/**" },
        { "path": "$APPLOCALDATA/**" }
      ]
    }
  ]
}
```

`fs:read-meta` is a **group** permission (no `allow-` prefix) — it bundles
`fs:allow-fstat`, `fs:allow-lstat`, `fs:allow-stat`, and `fs:allow-exists`.
Tauri 2.x rejects the literal `fs:allow-read-meta` identifier with a long
"expected one of …" diagnostic. We do **not** grant `fs:default` because
that's far too broad (includes write/rename/remove).

`$HOME/**` is the widest grant — it covers every per-app and per-user folder
on macOS / Linux, and on Windows resolves to the user's profile. The other
five entries are belt-and-suspenders for platforms where Tauri resolves
`$HOME` differently or where the user has redirected their per-content
folders elsewhere.

`fs:allow-read-meta` is granted because the drag-drop flow needs to call
`stat()` on the dropped path to confirm it's a real file before sending the
path to the sidecar. We do **not** grant `fs:allow-write` or
`fs:allow-remove` to the WebView — all writes happen on the Rust/Python side
where we control the destination paths directly.

`dialog:default` covers `dialog:allow-open`, which the empty-state
component uses for the "or click to browse" fallback when the user can't or
doesn't want to drag.

## Defense in depth

This is **layer 1**. Layer 2 is the sidecar's own `_resolve_video_path()`,
which independently re-checks: existence, is-file, home-scope, extension,
size, duration. Both layers must pass before transcription starts. If either
side has a bug, the other catches it.

The sidecar's home-scope check is intentionally narrower than Tauri's
allowlist (only `$HOME`, no `$DOCUMENT/$DOWNLOAD/$VIDEO`). On macOS those
extras all resolve under `$HOME` anyway — but on Linux/Windows the per-user
content folders can be elsewhere. We tighten that gap when we port to
Windows; for now the sidecar's check rejects anything outside `~` even if
Tauri would have allowed it.

## Consequences

**Positive**

- WebView can't touch `/etc`, `/private/var`, `/System`, `/Volumes/*`, or
  any other user's home — even if there's a Tauri command bug or a JS
  injection. The kernel returns EACCES at the Tauri layer.
- The dialog plugin's open-file flow works without us hand-rolling a
  custom command.
- Stat-only access (`fs:allow-read-meta`) lets the WebView confirm a
  dropped path is a real file before posting it to the sidecar, without
  granting full file-content read access.

**Negative**

- If a user keeps videos on an external mount under `/Volumes/...`, drag-drop
  will silently reject them. We need a "this file isn't accessible — try
  moving it to ~/Movies" error message in the UI for that case. Filed as
  a known limitation; revisit if it actually bites.
- The allowlist uses scope-variable placeholders (`$HOME`, `$VIDEO`, etc.)
  that Tauri 2.x resolves at runtime. The set of available variables is
  Tauri-version-coupled. If we upgrade to 2.x.y and one of these is
  renamed/removed, the build will fail loudly — better than failing open.

## Alternatives considered

- **No fs scope at all (use the Rust side for everything).** Means the
  drag-drop event handler in the WebView can't stat the file, so we'd
  have to round-trip every drop event to a custom Tauri command for
  validation. More code, no real security benefit (the sidecar already
  re-validates). Rejected.
- **Allow `**` (everything).** Would defeat the point of the capability
  system — a malicious page loaded in the WebView could read `~/.ssh`.
  Not happening.
- **User-picked paths only (no scope, prompt the OS picker every time).**
  Annoying UX — the F1 flow explicitly wants drag-drop to work. Rejected.

## Verification

Built and ran the app with this capability. Drag-drop from `~/Developer/...`
into the window resolves to an absolute path that the sidecar accepts.
Dropping a file from `/private/var/...` triggers a Tauri-side
`fs:allowed-path-not-allowed` error in the console — exactly what we want.

When we expand to a packaged app or distribute to others (post-F6), this
ADR is the touchpoint for tightening: we should probably revisit whether
`$HOME/**` is too broad and switch to `$VIDEO/**` + `$DOWNLOAD/**` +
user-picked. For personal use today the broader scope is fine.

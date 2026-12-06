#!/usr/bin/env bash
#
# Local development entry point for TextBased.
#
# Tauri orchestrates everything via `cargo tauri dev`:
#   - Tauri reads `src-tauri/tauri.conf.json` and runs `beforeDevCommand` to
#     start the Angular dev server on http://localhost:4200.
#   - Tauri reserves a free TCP port and spawns the Python sidecar with
#     --port=NNNN (see docs/decisions/0003-port-handshake.md).
#   - Tauri loads the Angular dev server in the WebView.
#
# The sidecar binary in dev is the wrapper script
# `src-tauri/binaries/textbased-sidecar-<target-triple>` which activates
# `sidecar/.venv` and execs `python -m sidecar.app.main "$@"` from the repo root. See
# docs/decisions/0002-tauri-2x-sidecar.md for the naming contract.
#
# Pre-flight requirements (see docs/setup.md):
#   - `cargo --version`        (Rust 1.77.2+)
#   - `python --version`       (== 3.11.9, pinned via .python-version)
#   - `node --version`         (>= 20)
#   - `ffmpeg -version`        (6+, with libx264)
# sidecar/.venv and ui/node_modules are created on first run.
#

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# pyenv's shims aren't on PATH in non-interactive shells. If pyenv is installed,
# prepend its shim directory so `python` resolves to the version pinned by
# .python-version (3.11.9). Cargo's bin dir gets the same treatment so this
# script works whether or not the user has sourced ~/.cargo/env.
[ -d "$HOME/.pyenv/shims" ] && export PATH="$HOME/.pyenv/shims:$PATH"
[ -d "$HOME/.cargo/bin" ]   && export PATH="$HOME/.cargo/bin:$PATH"

missing=()
command -v cargo  >/dev/null 2>&1 || missing+=("cargo (run: docs/setup.md)")
command -v python >/dev/null 2>&1 || missing+=("python (run: pyenv install 3.11.9)")
command -v node   >/dev/null 2>&1 || missing+=("node (run: brew install node@20)")
command -v ffmpeg >/dev/null 2>&1 || missing+=("ffmpeg (run: brew install ffmpeg)")
cargo tauri --version >/dev/null 2>&1 || missing+=("cargo-tauri (run: cargo install tauri-cli@^2 --locked)")

if [ ${#missing[@]} -gt 0 ]; then
  printf 'missing required tools:\n' >&2
  printf '  - %s\n' "${missing[@]}" >&2
  exit 1
fi

if [ ! -d "sidecar/.venv" ]; then
  echo "first-time setup: creating sidecar/.venv ..."
  ( cd sidecar && python -m venv .venv && .venv/bin/pip install --upgrade pip \
    && .venv/bin/pip install -r requirements.txt )
fi

if [ ! -d "ui/node_modules" ]; then
  echo "first-time setup: installing UI deps ..."
  ( cd ui && npm install )
fi

echo "starting TextBased (Tauri owns sidecar + Angular lifecycles) ..."
cd "$REPO_ROOT/src-tauri"
exec cargo tauri dev

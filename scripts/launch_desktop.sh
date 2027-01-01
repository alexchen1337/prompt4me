#!/usr/bin/env bash
set -euo pipefail

# One-command launcher for prompt4me Desktop (daemon + OS watchers + Electron floating pill).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

export PROMPT4ME_DESKTOP_WATCHERS=1
exec prompt4me desktop "$@"

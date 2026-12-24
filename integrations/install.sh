#!/usr/bin/env bash
# CodeDNA one-line installer: installs the CLI if it is missing, then runs `codedna install`.
#
#   bash <(curl -fsSL https://raw.githubusercontent.com/Larens94/codedna/main/integrations/install.sh)
#   bash <(curl -fsSL https://raw.githubusercontent.com/Larens94/codedna/main/integrations/install.sh) cursor codex
#
# Without arguments the agent in use is detected. Existing instruction files and settings are
# extended by `codedna install`, never replaced.

set -euo pipefail

REPO_URL="git+https://github.com/Larens94/codedna.git"
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
export PATH="$HOME/.local/bin:$PATH"

if ! command -v codedna >/dev/null 2>&1; then
    if command -v pipx >/dev/null 2>&1; then
        pipx install "$REPO_URL"
    elif command -v uv >/dev/null 2>&1; then
        uv tool install "$REPO_URL"
    else
        echo "CodeDNA needs pipx or uv, and Python 3.11 or newer." >&2
        echo "Install pipx (https://pipx.pypa.io), then run this again." >&2
        exit 1
    fi
fi

if [[ $# -gt 0 ]]; then
    codedna install --path "$REPO_ROOT" --no-wiki-sync --tools "$@"
else
    codedna install --path "$REPO_ROOT" --no-wiki-sync
fi

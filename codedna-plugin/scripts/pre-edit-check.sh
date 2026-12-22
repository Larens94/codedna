#!/usr/bin/env bash
# CodeDNA PreToolUse hook — injects the rules of the file being edited and of the files it imports.
# Falls back to a plain reminder when the codedna CLI is not installed. Never blocks the edit.
set -uo pipefail

EVENT=$(cat)

if command -v codedna >/dev/null 2>&1; then
  OUT=$(printf '%s' "$EVENT" | codedna context --hook 2>/dev/null || true)
  if [[ -n "$OUT" ]]; then
    printf '%s\n' "$OUT"
    exit 0
  fi
fi

FILE=$(printf '%s' "$EVENT" | python3 -c "
import sys, json
try:
    print((json.load(sys.stdin).get('tool_input') or {}).get('file_path', ''))
except Exception:
    print('')
" 2>/dev/null || true)

case "$FILE" in
  *.py|*.ts|*.tsx|*.js|*.jsx|*.mjs|*.go|*.rs|*.java|*.kt|*.kts|*.swift|*.rb|*.cs|*.php) ;;
  *) exit 0 ;;
esac

if [[ -f "$FILE" ]] && head -15 "$FILE" | grep -q "exports:"; then
  echo "[CodeDNA] Source file. Before editing: (1) read the header, (2) check exports/used_by/rules/agent, (3) plan your agent: line."
fi

exit 0

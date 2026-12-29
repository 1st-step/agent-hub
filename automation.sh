#!/usr/bin/env bash
# Optional maintainer integration. Not required by the installer.
set -euo pipefail
core="$HOME/.agents/scripts/core-push.sh"
if [[ ! -f "$core" ]]; then
  echo "Local maintainer tools unavailable. See AGENTS.md for standalone checks." >&2
  exit 1
fi
case "${1:-}" in
  commit)
    export COMMIT_ONLY=1 COMMIT_SUBJECT="${2:?Supply a subject}" COMMIT_BODY="${3:-}"
    exec bash "$core" ;;
  push) exec bash "$core" push ;;
  *) echo 'Use: ./automation.sh commit SUBJECT [BODY] | push' >&2; exit 2 ;;
esac

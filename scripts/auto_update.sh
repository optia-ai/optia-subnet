#!/usr/bin/env bash
# Pull the newest release tag and restart PM2 processes if the code changed.
# Run from the repo root every 30 minutes:
#   pm2 start scripts/auto_update.sh --name sn47-autoupdate --cron "*/30 * * * *" --no-autorestart
set -euo pipefail
cd "$(dirname "$0")/.."
git fetch --tags --quiet
latest=$(git tag --list 'v*' --sort=-v:refname | head -1)
current=$(git describe --tags --exact-match 2>/dev/null || echo none)
if [ -z "$latest" ] || [ "$latest" = "$current" ]; then
  exit 0
fi
# a tag that already failed its tests here is skipped until a newer one appears
if [ -f .sn47-bad-tag ] && [ "$(cat .sn47-bad-tag)" = "$latest" ]; then
  exit 0
fi
previous=$(git rev-parse HEAD)
echo "$(date -u +%FT%TZ) updating $current -> $latest"
git checkout --quiet "$latest"
.venv/bin/pip install --quiet -e .
if .venv/bin/python -c "import pytest" 2>/dev/null; then
  if ! .venv/bin/python -m pytest -q; then
    echo "tests failed on $latest, rolling back to $previous"
    echo "$latest" > .sn47-bad-tag
    git checkout --quiet "$previous"
    .venv/bin/pip install --quiet -e .
    exit 1
  fi
fi
for p in sn47-validator sn47-miner; do pm2 describe "$p" >/dev/null 2>&1 && pm2 restart "$p" --update-env; done
echo "now on $latest"

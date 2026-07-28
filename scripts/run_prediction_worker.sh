#!/usr/bin/env bash

set -euo pipefail

PROJECT_DIR="${AI_HEALTH_PROJECT_DIR:-$HOME/workbench/AH_web_development_assignment}"
WORKER_PYTHON="${AI_HEALTH_WORKER_PYTHON:-$HOME/.venvs/ai-health-worker/bin/python}"

cd "$PROJECT_DIR"

if [[ ! -x "$WORKER_PYTHON" ]]; then
    echo "Worker Python is missing: $WORKER_PYTHON" >&2
    exit 1
fi

if [[ -f .env ]]; then
    set -a
    source .env
    set +a
fi

# The deployed API, Redis, media files, and worker all run on this Mac.
export REDIS_HOST="${WORKER_REDIS_HOST:-localhost}"
export REDIS_PORT="${WORKER_REDIS_PORT:-6379}"
export MEDIA_ROOT="${WORKER_MEDIA_ROOT:-$PROJECT_DIR/media}"

exec "$WORKER_PYTHON" -u -m worker.main

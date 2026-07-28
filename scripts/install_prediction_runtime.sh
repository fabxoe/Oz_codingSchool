#!/usr/bin/env bash

set -euo pipefail

PROJECT_DIR="${AI_HEALTH_PROJECT_DIR:-$HOME/workbench/AH_web_development_assignment}"
WORKER_VENV="${AI_HEALTH_WORKER_VENV:-$HOME/.venvs/ai-health-worker}"
MODEL_DIR="$PROJECT_DIR/worker/models/pneumonia_ensemble_v1"
PLIST_PATH="$HOME/Library/LaunchAgents/com.ozcoding.ai-health-worker.plist"
WORKER_LOG="$HOME/Library/Logs/ai-health-worker.log"
WORKER_ERROR_LOG="$HOME/Library/Logs/ai-health-worker.err.log"
SERVICE_NAME="gui/$(id -u)/com.ozcoding.ai-health-worker"

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

cd "$PROJECT_DIR"

if [[ ! -f "$MODEL_DIR/manifest.json" ]]; then
    echo "Prediction model is missing: $MODEL_DIR" >&2
    exit 1
fi

if ! command -v redis-server >/dev/null 2>&1; then
    brew install redis
fi
brew services start redis >/dev/null 2>&1 || brew services restart redis

for _ in {1..20}; do
    if redis-cli ping 2>/dev/null | grep -q PONG; then
        break
    fi
    sleep 1
done
redis-cli ping | grep -q PONG

# Homebrew Redis도 Compose와 같은 내구성 정책을 사용한다. CONFIG REWRITE로
# 재부팅 후 brew service가 다시 시작돼도 AOF 설정이 유지되게 한다.
redis-cli --raw CONFIG SET appendonly yes | grep -q "^OK$"
redis-cli --raw CONFIG SET appendfsync everysec | grep -q "^OK$"
redis-cli --raw CONFIG REWRITE | grep -q "^OK$"
test "$(redis-cli --raw CONFIG GET appendonly | tail -n 1)" = "yes"
test "$(redis-cli --raw CONFIG GET appendfsync | tail -n 1)" = "everysec"

uv python install 3.13
mkdir -p "$(dirname "$WORKER_VENV")"

# Worker 의존성은 pyproject.toml/uv.lock의 ai group이 단일 기준이다.
# 절대 경로의 별도 환경을 사용해 FastAPI용 프로젝트 .venv와 분리한다.
UV_PROJECT_ENVIRONMENT="$WORKER_VENV" \
    uv sync \
        --locked \
        --python 3.13 \
        --only-group ai \
        --no-install-project

"$WORKER_VENV/bin/python" -c \
    "import numpy, PIL, redis, torch, torchvision"

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"

cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ozcoding.ai-health-worker</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>${PROJECT_DIR}/scripts/run_prediction_worker.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${PROJECT_DIR}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>AI_HEALTH_PROJECT_DIR</key>
        <string>${PROJECT_DIR}</string>
        <key>AI_HEALTH_WORKER_PYTHON</key>
        <string>${WORKER_VENV}/bin/python</string>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>10</integer>
    <key>StandardOutPath</key>
    <string>${WORKER_LOG}</string>
    <key>StandardErrorPath</key>
    <string>${WORKER_ERROR_LOG}</string>
</dict>
</plist>
PLIST

plutil -lint "$PLIST_PATH"
: > "$WORKER_LOG"
: > "$WORKER_ERROR_LOG"

if launchctl print "$SERVICE_NAME" >/dev/null 2>&1; then
    # A self-hosted Actions runner can restart an existing GUI service, but
    # cannot reliably bootstrap it after removing it from the GUI domain.
    launchctl kickstart -k "$SERVICE_NAME"
else
    launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
    launchctl enable "$SERVICE_NAME"
    launchctl kickstart -k "$SERVICE_NAME"
fi

echo "Prediction runtime installation completed."

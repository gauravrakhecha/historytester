#!/usr/bin/env bash
# macOS / Linux helper. Beginners on a Mac should use Install-QuantDesk.command.
# Default: pull the published image. Developers can set QUANTDESK_BUILD=1 to build.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE="${QUANTDESK_IMAGE:-ghcr.io/gauravrakhecha/quantdesk:latest}"
COMPOSE=(docker compose -f docker-compose.yml)
if [ "${QUANTDESK_BUILD:-0}" = "1" ]; then
  COMPOSE+=(-f docker-compose.build.yml)
fi

usage() {
  cat <<'EOF'
Usage: ./quantdesk.sh [start|update|stop]

  start   Pull the image if needed, start QuantDesk, open http://localhost:8501
  update  Pull the newest image and recreate the container; keeps user data
  stop    Stop the container; keeps user data

Developers: QUANTDESK_BUILD=1 ./quantdesk.sh start
EOF
}

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "[ERROR] Docker was not found. Install Docker Desktop or Docker Engine, then retry." >&2
    exit 1
  fi
  if ! docker info >/dev/null 2>&1; then
    echo "[ERROR] Docker is installed but the engine is not running. Start Docker and retry." >&2
    exit 1
  fi
}

wait_healthy() {
  local attempt
  local port="${QUANTDESK_PORT:-8501}"
  echo "[INFO] Waiting for http://localhost:${port} to become healthy..."
  for attempt in $(seq 1 60); do
    if command -v curl >/dev/null 2>&1; then
      if curl -fsS "http://127.0.0.1:${port}/_stcore/health" >/dev/null 2>&1; then
        return 0
      fi
    elif python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${port}/_stcore/health', timeout=3)" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "[ERROR] QuantDesk did not become healthy after ${attempt} checks. Check: docker compose logs" >&2
  exit 1
}

open_browser() {
  local url="http://localhost:${QUANTDESK_PORT:-8501}"
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$url" >/dev/null 2>&1 || true
  elif command -v open >/dev/null 2>&1; then
    open "$url" >/dev/null 2>&1 || true
  else
    echo "[INFO] Open $url in your browser."
  fi
}

cmd="${1:-start}"
case "$cmd" in
  start)
    need_docker
    echo "[INFO] Starting QuantDesk..."
    if [ "${QUANTDESK_BUILD:-0}" = "1" ]; then
      "${COMPOSE[@]}" up -d --build
    else
      "${COMPOSE[@]}" pull
      "${COMPOSE[@]}" up -d
    fi
    wait_healthy
    echo "[SUCCESS] QuantDesk is ready at http://localhost:${QUANTDESK_PORT:-8501}"
    open_browser
    ;;
  update)
    need_docker
    echo "[INFO] Updating QuantDesk. User data is not deleted."
    if [ "${QUANTDESK_BUILD:-0}" = "1" ]; then
      "${COMPOSE[@]}" up -d --build
    else
      "${COMPOSE[@]}" pull
      "${COMPOSE[@]}" up -d
    fi
    wait_healthy
    echo "[SUCCESS] QuantDesk was updated. User data was kept."
    ;;
  stop)
    need_docker
    "${COMPOSE[@]}" stop
    echo "[SUCCESS] QuantDesk stopped. User data was not removed."
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    usage >&2
    exit 1
    ;;
esac

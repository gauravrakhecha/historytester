#!/usr/bin/env bash
# macOS / Linux equivalent of QuantDesk.bat / QuantDesk-Update.bat / QuantDesk-Stop.bat
set -euo pipefail
cd "$(dirname "$0")"

usage() {
  cat <<'EOF'
Usage: ./quantdesk.sh [start|update|stop]

  start   Build on first run if needed, start QuantDesk, open http://localhost:8501
  update  Rebuild the image and recreate the container; keeps the userdata volume
  stop    Stop the container; keeps the userdata volume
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
  echo "[INFO] Waiting for http://localhost:8501 to become healthy..."
  for attempt in $(seq 1 60); do
    if command -v curl >/dev/null 2>&1; then
      if curl -fsS "http://127.0.0.1:8501/_stcore/health" >/dev/null 2>&1; then
        return 0
      fi
    elif python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3)" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "[ERROR] QuantDesk did not become healthy after ${attempt} checks. Check: docker compose logs" >&2
  exit 1
}

open_browser() {
  local url="http://localhost:8501"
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
    if docker image inspect quantdesk:local >/dev/null 2>&1; then
      echo "[INFO] Starting QuantDesk..."
      docker compose up -d
    else
      echo "[INFO] First run: building the QuantDesk image..."
      docker compose up -d --build
    fi
    wait_healthy
    echo "[SUCCESS] QuantDesk is ready at http://localhost:8501"
    open_browser
    ;;
  update)
    need_docker
    echo "[INFO] Rebuilding the image. The quantdesk-userdata volume is not deleted."
    docker compose up -d --build
    wait_healthy
    echo "[SUCCESS] QuantDesk was updated. User data was kept."
    ;;
  stop)
    need_docker
    docker compose stop
    echo "[SUCCESS] QuantDesk stopped. The userdata volume was not removed."
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    usage >&2
    exit 1
    ;;
esac

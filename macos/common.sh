#!/usr/bin/env bash
# Shared helpers for the beginner QuantDesk macOS launchers.

qd_home() { echo "${HOME}/QuantDesk"; }
qd_data() { echo "$(qd_home)/data"; }
qd_logs() { echo "$(qd_home)/logs"; }

qd_log_file() {
  mkdir -p "$(qd_logs)"
  echo "$(qd_logs)/quantdesk-$(date +%Y%m%d).log"
}

qd_log() {
  echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$(qd_log_file)"
}

qd_fail() {
  local problem="$1"
  local todo="$2"
  qd_log "ERROR: ${problem}"
  qd_log "WHAT TO DO: ${todo}"
  echo
  echo "${problem}"
  echo
  echo "What to do:"
  echo "${todo}"
  echo
  echo "A log file was saved here:"
  echo "$(qd_log_file)"
  exit 1
}

qd_compose_env() { echo "$(qd_home)/compose.env"; }

qd_load_env() {
  QUANTDESK_PORT=8501
  QUANTDESK_HOST_DATA="$(qd_data)"
  QUANTDESK_IMAGE="ghcr.io/gauravrakhecha/quantdesk:latest"
  if [ -f "$(qd_compose_env)" ]; then
    # shellcheck disable=SC1090
    set -a
    . "$(qd_compose_env)"
    set +a
  fi
}

qd_write_env() {
  mkdir -p "$(qd_home)"
  cat > "$(qd_compose_env)" <<EOF
# QuantDesk settings for this computer. Safe to keep. Do not put passwords here.
QUANTDESK_PORT=${QUANTDESK_PORT}
QUANTDESK_HOST_DATA=${QUANTDESK_HOST_DATA}
QUANTDESK_IMAGE=${QUANTDESK_IMAGE}
EOF
}

qd_port_free() {
  local port="$1"
  python3 - "$port" <<'PY'
import socket, sys
port = int(sys.argv[1])
s = socket.socket()
try:
    s.bind(("127.0.0.1", port))
except OSError:
    sys.exit(1)
finally:
    s.close()
PY
}

qd_own_port() {
  local port="$1"
  curl -fsS "http://127.0.0.1:${port}/_stcore/health" >/dev/null 2>&1
}

qd_pick_port() {
  qd_load_env
  local preferred="${QUANTDESK_PORT:-8501}"
  if qd_own_port "$preferred" || qd_port_free "$preferred"; then
    echo "$preferred"
    return
  fi
  local port
  for port in $(seq 8502 8599); do
    if qd_own_port "$port" || qd_port_free "$port"; then
      qd_log "Port ${preferred} is busy. Using ${port} instead."
      echo "$port"
      return
    fi
  done
  qd_fail "QuantDesk could not find a free door (port) between 8501 and 8599." "Close other programs that might be using those ports, restart the Mac, then open QuantDesk again."
}

qd_docker_ready() {
  docker info >/dev/null 2>&1
}

qd_start_docker() {
  if [ -d "/Applications/Docker.app" ]; then
    open -a Docker >/dev/null 2>&1 || true
    return 0
  fi
  return 1
}

qd_wait_docker() {
  local i
  echo "Waiting for Docker to finish starting. This can take a few minutes the first time..."
  for i in $(seq 1 96); do
    if qd_docker_ready; then
      return 0
    fi
    if [ $((i % 6)) -eq 0 ]; then
      echo "Still waiting for Docker..."
    fi
    sleep 5
  done
  return 1
}

qd_assert_docker() {
  if qd_docker_ready; then
    return 0
  fi
  echo "Docker is installed but not running yet. Starting it now..."
  if ! qd_start_docker; then
    qd_fail "Docker Desktop is installed but QuantDesk could not find the Docker app." "Open Applications, start Docker, wait until it is running, then open QuantDesk again."
  fi
  if ! qd_wait_docker; then
    qd_fail "Docker did not finish starting." "Open Docker yourself, wait until it is idle, then open QuantDesk again."
  fi
}

qd_compose() {
  qd_load_env
  export QUANTDESK_PORT QUANTDESK_HOST_DATA QUANTDESK_IMAGE
  qd_log "docker compose $*"
  (cd "$(qd_home)" && docker compose --env-file "$(qd_compose_env)" "$@")
}

qd_wait_healthy() {
  qd_load_env
  local i
  echo "QuantDesk is starting. Please wait..."
  for i in $(seq 1 90); do
    if qd_own_port "${QUANTDESK_PORT}"; then
      return 0
    fi
    sleep 2
  done
  return 1
}

qd_open_browser() {
  qd_load_env
  open "http://localhost:${QUANTDESK_PORT}" >/dev/null 2>&1 || true
}

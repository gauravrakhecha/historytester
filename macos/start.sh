#!/usr/bin/env bash
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"

if [ ! -f "$(qd_home)/docker-compose.yml" ]; then
  qd_fail "QuantDesk is not installed on this Mac yet." "Double-click Install-QuantDesk.command and follow the numbered steps."
fi

qd_assert_docker
port="$(qd_pick_port)"
qd_load_env
QUANTDESK_PORT="$port"
qd_write_env
echo "Starting QuantDesk..."
if ! qd_compose up -d; then
  qd_pull
  qd_compose up -d
fi
if ! qd_wait_healthy; then
  qd_fail "QuantDesk started but the page did not become ready." "Wait one minute, then double-click the QuantDesk icon again."
fi
echo "QuantDesk is ready at http://localhost:${QUANTDESK_PORT}"
qd_open_browser

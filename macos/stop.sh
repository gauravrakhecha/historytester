#!/usr/bin/env bash
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
if ! qd_docker_ready; then
  echo "QuantDesk is already stopped."
  exit 0
fi
qd_compose stop
echo "QuantDesk stopped. Your saved work is still on this Mac."

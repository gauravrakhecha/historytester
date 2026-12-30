#!/usr/bin/env bash
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
qd_assert_docker
echo "Downloading the newest QuantDesk. Your saved work stays on this Mac."
qd_compose pull
qd_compose up -d
if ! qd_wait_healthy; then
  qd_fail "The update downloaded but QuantDesk did not become ready." "Double-click the QuantDesk icon. If the page still does not open, restart the Mac and try Update QuantDesk again."
fi
echo "QuantDesk was updated. Your data, strategies, and settings were kept."
qd_open_browser

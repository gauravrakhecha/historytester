#!/usr/bin/env bash
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
data="$(qd_data)"
if [ ! -d "$data" ]; then
  qd_fail "QuantDesk has not saved any data yet." "Open QuantDesk once, then run Backup QuantDesk again."
fi
if qd_docker_ready; then
  echo "Stopping QuantDesk so the backup is consistent..."
  qd_compose stop || echo "QuantDesk could not be stopped. The backup will still run."
fi
stamp="$(date +%Y%m%d-%H%M)"
zip_path="${HOME}/Documents/QuantDesk-backup-${stamp}.zip"
echo "Saving a backup to:"
echo "$zip_path"
(cd "$data" && zip -qry "$zip_path" .)
qd_log "Backup written to ${zip_path}"
echo "Backup finished. Keep that zip file somewhere safe."

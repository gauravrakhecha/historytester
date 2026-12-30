#!/usr/bin/env bash
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/common.sh"
echo "Type the full path of the QuantDesk backup zip, then press Return."
echo "Example: ${HOME}/Documents/QuantDesk-backup-20261230-1200.zip"
read -r zip_path
if [ ! -f "$zip_path" ]; then
  qd_fail "That backup file was not found." "Check the file name in Documents and try Restore QuantDesk again."
fi
echo "This will replace the QuantDesk data on this Mac with the backup."
printf "Type YES to continue: "
read -r answer
if [ "$answer" != "YES" ]; then
  echo "Restore cancelled."
  exit 0
fi
if qd_docker_ready; then
  qd_compose stop || true
fi
data="$(qd_data)"
if [ -d "$data" ]; then
  safety="$(qd_home)/data-before-restore-$(date +%Y%m%d-%H%M%S)"
  if [ -e "$safety" ]; then
    safety="${safety}-$$"
  fi
  mv "$data" "$safety"
  qd_log "Moved current data to ${safety}"
  echo "A safety copy of the previous data was kept at:"
  echo "$safety"
fi
mkdir -p "$data"
unzip -q "$zip_path" -d "$data"
echo "Restore finished. Double-click the QuantDesk icon to open the app."

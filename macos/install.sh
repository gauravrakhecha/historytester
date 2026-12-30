#!/usr/bin/env bash
# Beginner installer for QuantDesk on macOS. Safe to run more than once.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=common.sh
. "$(cd "$(dirname "$0")" && pwd)/common.sh"

echo "==================================================="
echo "  QuantDesk setup"
echo "==================================================="
echo "This helper installs QuantDesk so you can open it like any other app."
echo

mkdir -p "$(qd_home)" "$(qd_data)" "$(qd_logs)"
qd_log "Installer started from ${ROOT}"

echo "Step 1. Checking this Mac"
if [ "$(uname -s)" != "Darwin" ]; then
  qd_fail "This installer is for a Mac." "On Windows, double-click Install-QuantDesk.bat. On Linux, follow docs/DOCKER.md."
fi
echo "macOS is ready."

echo
echo "Step 2. Checking Docker Desktop"
need_docker_install=0
if ! command -v docker >/dev/null 2>&1 && [ ! -d "/Applications/Docker.app" ]; then
  need_docker_install=1
fi

if [ "$need_docker_install" -eq 1 ]; then
  echo "Docker Desktop is not installed yet."
  echo "Docker Desktop is a free helper that lets QuantDesk run in its own safe box."
  printf "Install Docker Desktop now? Type Y for yes or N for no: "
  read -r choice
  case "$choice" in
    Y|y) ;;
    *) qd_fail "Docker Desktop is required, and it was not installed." "Run Install QuantDesk again and type Y, or install Docker Desktop from https://www.docker.com/products/docker-desktop/ and then run Install QuantDesk again." ;;
  esac
  if command -v brew >/dev/null 2>&1; then
    echo "Installing Docker Desktop with Homebrew. Please wait..."
    brew install --cask docker
  else
    arch="$(uname -m)"
    if [ "$arch" = "arm64" ]; then
      dmg="https://desktop.docker.com/mac/main/arm64/Docker.dmg"
    else
      dmg="https://desktop.docker.com/mac/main/amd64/Docker.dmg"
    fi
    echo "Opening the official Docker Desktop download..."
    open "$dmg" || open "https://www.docker.com/products/docker-desktop/"
    echo "1. Open the downloaded Docker file."
    echo "2. Drag Docker into Applications."
    echo "3. Open Docker from Applications and accept the first-run questions."
    echo "4. Then double-click Install-QuantDesk.command again."
    qd_fail "Docker Desktop still needs to be installed by you." "Finish the Docker install from the window that just opened, then double-click Install-QuantDesk.command again."
  fi
fi

echo
echo "Step 3. Starting Docker Desktop"
qd_assert_docker
echo "Docker Desktop is running."

echo
echo "Step 4. Copying QuantDesk onto this Mac"
cp "${ROOT}/docker-compose.yml" "$(qd_home)/docker-compose.yml"
cp "${ROOT}/macos/"*.sh "$(qd_home)/"
chmod +x "$(qd_home)/"*.sh
if [ -f "${ROOT}/assets/quantdesk.ico" ]; then
  cp "${ROOT}/assets/quantdesk.ico" "$(qd_home)/quantdesk.ico"
fi
port="$(qd_pick_port)"
QUANTDESK_PORT="$port"
QUANTDESK_HOST_DATA="$(qd_data)"
QUANTDESK_IMAGE="ghcr.io/gauravrakhecha/quantdesk:latest"
qd_write_env
echo "Your QuantDesk files are in $(qd_home)"
echo "Your saved work will be in $(qd_data)"
qd_migrate_volume

echo
echo "Step 5. Downloading QuantDesk"
echo "This can take several minutes the first time. Please leave this window open."
qd_pull
echo "Download finished."

echo
echo "Step 6. Creating desktop icons"
DESKTOP="${HOME}/Desktop"
if [ ! -d "$DESKTOP" ]; then
  DESKTOP="${HOME}/Desktop"
fi
make_command() {
  local name="$1"
  local script="$2"
  local path="${DESKTOP}/${name}.command"
  cat > "$path" <<EOF
#!/bin/bash
cd "\$HOME/QuantDesk"
exec "\$HOME/QuantDesk/${script}"
EOF
  chmod +x "$path"
}
make_command "QuantDesk" "start.sh"
make_command "Update QuantDesk" "update.sh"
make_command "Stop QuantDesk" "stop.sh"
make_command "Backup QuantDesk" "backup.sh"
make_command "Restore QuantDesk" "restore.sh"
echo "Desktop icons are ready."

echo
echo "Step 7. Opening QuantDesk"
qd_compose up -d
if ! qd_wait_healthy; then
  qd_fail "QuantDesk was installed but the page did not open yet." "Wait one minute, then double-click the QuantDesk icon on the desktop."
fi
qd_open_browser
echo
echo "QuantDesk is ready."
echo "Next time, double-click the QuantDesk icon on the desktop."
echo "To enter Upstox keys: open the left sidebar, paste the API Key and Secret, then click Save to .env."
qd_log "Installer finished successfully"

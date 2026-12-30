#!/bin/bash
cd "$(dirname "$0")"
chmod +x ./macos/*.sh ./Install-QuantDesk.command 2>/dev/null || true
./macos/install.sh
status=$?
echo
if [ $status -ne 0 ]; then
  echo "Setup did not finish. Read the message above."
  echo "A log file is saved in: $HOME/QuantDesk/logs"
fi
echo "You can close this window."
read -r -p "Press Return to close..."
exit $status

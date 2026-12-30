#!/bin/bash
if [ -x "$HOME/QuantDesk/backup.sh" ]; then
  "$HOME/QuantDesk/backup.sh"
  status=$?
else
  echo "QuantDesk is not installed yet."
  echo "Double-click Install-QuantDesk.command first."
  status=1
fi
read -r -p "Press Return to close..."
exit $status

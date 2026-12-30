#!/bin/bash
if [ -x "$HOME/QuantDesk/stop.sh" ]; then
  "$HOME/QuantDesk/stop.sh"
  status=$?
else
  echo "QuantDesk is not installed yet."
  echo "Double-click Install-QuantDesk.command first."
  status=1
fi
read -r -p "Press Return to close..."
exit $status

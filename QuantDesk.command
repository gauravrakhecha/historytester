#!/bin/bash
cd "$HOME/QuantDesk" 2>/dev/null || cd "$(dirname "$0")"
if [ -x "$HOME/QuantDesk/start.sh" ]; then
  exec "$HOME/QuantDesk/start.sh"
fi
echo "QuantDesk is not installed yet."
echo "Double-click Install-QuantDesk.command first."
read -r -p "Press Return to close..."
exit 1

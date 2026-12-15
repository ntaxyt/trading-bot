#!/bin/bash
# Double-click me (Mac). First time: right-click > Open, then click Open.
cd "$(dirname "$0")" || exit 1
echo "Starting your trading bot..."
if ! command -v python3 >/dev/null 2>&1; then
  osascript -e 'display dialog "Python 3 is needed first. I will open python.org: download, install, then double-click Start Trading Bot again." buttons {"OK"}'
  open "https://www.python.org/downloads/"
  exit 1
fi
# The supervisor keeps the bot running: restarts it after a crash or freeze, repairs a broken
# .venv, rolls back an update that fails its health check, and rotates the logs.
python3 -m tradingbot.selfheal supervise --console --open
echo "The bot has stopped. Press Enter to close this window."
read -r

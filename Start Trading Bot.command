#!/bin/bash
# Double-click me (Mac). First time: right-click > Open, then click Open.
cd "$(dirname "$0")" || exit 1
echo "Starting your trading bot..."
if ! command -v python3 >/dev/null 2>&1; then
  osascript -e 'display dialog "Python 3 is needed first. I will open python.org: download, install, then double-click Start Trading Bot again." buttons {"OK"}'
  open "https://www.python.org/downloads/"
  exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "First start: setting things up (2-5 minutes, only once)..."
  python3 -m venv .venv || { echo "Setup failed. Press Enter to close."; read -r; exit 1; }
fi
export TRADINGBOT_LAUNCHER=loop
while true; do
  if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
    .venv/bin/python -m pip install --upgrade pip >/dev/null
    .venv/bin/python -m pip install -r requirements.txt || { echo "Install failed. Check your internet, then try again. Press Enter."; read -r; exit 1; }
    touch .venv/.installed
  fi
  .venv/bin/python -m tradingbot start
  code=$?
  [ "$code" -eq 42 ] || break
  echo "Updated. Restarting the bot..."
  export TRADINGBOT_RESTARTED=1
done
echo "The bot has stopped. Press Enter to close this window."
read -r

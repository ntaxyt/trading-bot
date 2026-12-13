#!/bin/bash
# Runs the bot without a Terminal window. Started by "Trading Bot.app".
# Output goes to logs/bot.log in the bot's folder. Updates (exit code 42) restart it.
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs
export PATH="/Library/Frameworks/Python.framework/Versions/Current/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
note() { osascript -e "display notification \"$1\" with title \"Trading Bot\"" >/dev/null 2>&1; }
alert() { osascript -e "display dialog \"$1\" buttons {\"OK\"} default button 1 with title \"Trading Bot\" with icon caution" >/dev/null 2>&1; }

PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  p="$(command -v "$c" 2>/dev/null)" || continue
  "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1 && { PY="$p"; break; }
done

if [ ! -x .venv/bin/python ]; then
  if [ -z "$PY" ]; then
    alert "Python 3 is needed first. I'll open python.org: download, install, then open Trading Bot again."
    open "https://www.python.org/downloads/"
    exit 1
  fi
  note "First start: setting things up. This takes 2-5 minutes, only once."
  "$PY" -m venv .venv || { alert "Setup failed. See logs/bot.log in the bot's folder."; exit 1; }
fi

export TRADINGBOT_LAUNCHER=loop
while true; do
  if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
    .venv/bin/python -m pip install --upgrade pip >/dev/null
    .venv/bin/python -m pip install -r requirements.txt || { alert "Installing failed. Check your internet, then open Trading Bot again."; exit 1; }
    touch .venv/.installed
  fi
  echo "=== $(date) starting ==="
  .venv/bin/python -m tradingbot start
  code=$?
  [ "$code" -eq 42 ] || break
  echo "Updated. Restarting the bot..."
  export TRADINGBOT_RESTARTED=1
done
echo "=== $(date) stopped (code $code) ==="

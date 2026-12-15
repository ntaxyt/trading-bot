#!/bin/bash
# Runs the bot without a Terminal window. Started by "Trading Bot.app".
# Output goes to logs/bot.log in the bot's folder. The self-repair supervisor restarts it after
# updates, crashes and freezes (see tradingbot/selfheal.py).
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

if [ -z "$PY" ]; then
  alert "Python 3 is needed first. I'll open python.org: download, install, then open Trading Bot again."
  open "https://www.python.org/downloads/"
  exit 1
fi
[ -x .venv/bin/python ] || note "First start: setting things up. This takes 2-5 minutes, only once."

# The supervisor keeps the bot running: restarts it after a crash or freeze, repairs a broken
# .venv, rolls back an update that fails its health check, and rotates the logs.
# (--daemon = started by the Watchdog login item.)
case " $* " in *" --daemon "*) ;; *) set -- "$@" --open ;; esac  # opened by you: show the dashboard
echo "=== $(date) supervisor starting ==="
exec "$PY" -m tradingbot.selfheal supervise "$@"

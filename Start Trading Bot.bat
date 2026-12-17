@echo off
rem Double-click me (Windows). If Windows says "protected your PC":
rem click "More info", then "Run anyway".
setlocal
cd /d "%~dp0"
title Trading Bot
set PYTHONUTF8=1
echo Starting your trading bot...

rem Find a real Python 3 (the "py" launcher first; plain "python" can be a
rem fake Microsoft Store shortcut, so we test that it actually runs).
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=python"
if not defined PY (
  echo.
  echo Python 3.10 or newer is needed. Opening python.org for you.
  echo Install it and TICK "Add python.exe to PATH" on the first screen,
  echo then double-click "Start Trading Bot" again.
  start "" "https://www.python.org/downloads/windows/"
  pause
  exit /b 1
)

echo.
echo The dashboard opens in your browser. Keep this window open while the bot runs.
rem The supervisor keeps the bot running: restarts it after a crash or freeze, repairs a broken
rem .venv, rolls back an update that fails its health check, and rotates the logs.
%PY% -m tradingbot.selfheal supervise --console --open || goto :fail
echo.
echo The bot has stopped.
pause
exit /b 0

:fail
echo.
echo Setup failed. Check your internet connection and try again.
echo If it keeps failing, delete the ".venv" folder and double-click again.
pause
exit /b 1

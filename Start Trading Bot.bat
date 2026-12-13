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

if not exist ".venv\Scripts\python.exe" (
  echo First start: setting things up. This takes 2-5 minutes, only once...
  %PY% -m venv .venv || goto :fail
)

set "TRADINGBOT_LAUNCHER=loop"
:run
rem Install or update the bot's tools when needed.
set "NEED=0"
if not exist ".venv\.installed" set "NEED=1"
if exist ".venv\.installed" (
  for /f %%i in ('".venv\Scripts\python.exe" -c "import os; print(int(os.path.getmtime('requirements.txt') > os.path.getmtime('.venv/.installed')))"') do set "NEED=%%i"
)
if "%NEED%"=="1" (
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
  echo done> ".venv\.installed"
)

echo.
echo The dashboard opens in your browser. Keep this window open while the bot runs.
".venv\Scripts\python.exe" -m tradingbot start
if "%ERRORLEVEL%"=="42" (
  echo Updated. Restarting the bot...
  set "TRADINGBOT_RESTARTED=1"
  goto :run
)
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

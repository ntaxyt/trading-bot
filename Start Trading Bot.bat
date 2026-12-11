@echo off
rem Double-click me (Windows).
cd /d "%~dp0"
echo Starting your trading bot...
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo Python 3 is needed. Opening python.org - install it, tick "Add Python to PATH", then double-click this again.
  start https://www.python.org/downloads/
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  echo First start: setting things up, 2-5 minutes, only once...
  %PY% -m venv .venv || goto :fail
)
if not exist .venv\.installed (
  .venv\Scripts\python -m pip install --upgrade pip >nul
  .venv\Scripts\python -m pip install -r requirements.txt || goto :fail
  echo done> .venv\.installed
)
.venv\Scripts\python -m tradingbot start
pause
exit /b 0
:fail
echo Setup failed. Check your internet connection and try again.
pause
exit /b 1

"""Build the tidy "Trading Bot" folder (and optionally a ZIP of it).

    Trading Bot/
      Trading Bot.app              Mac: double-click, or drag to the Dock / Applications
      Trading Bot (Windows).bat    Windows: double-click (also adds Desktop + Start menu shortcuts)
      Read me first.txt
      Engine/                      the bot itself + your data (updates install here)

Usage:
    python3 scripts/build_package.py --out DIR [--zip] [--import-from OLD_BOT_FOLDER]

--import-from copies your settings, keys, trades, journal and history from an older copy.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import stat
import sys
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SRC))
from tradingbot import __label__, __version__  # noqa: E402
from tradingbot.updater import KEEP  # noqa: E402

SKIP_DIRS = {".git", ".venv", ".backup", ".pytest_cache", "__pycache__"}
TOP_SKIP = {"logs", "paper", "live", "data", "journal", "data_fake"}  # your data, only at the top level
USER_FILES = {k for k in KEEP if "." in k and not k.startswith(".git")} | {".env"}
# What to bring over from an older copy (not the Python environment or backups: they are rebuilt).
IMPORT = sorted(KEEP - {".venv", ".backup", ".git", "reports"})

APP_SCRIPT = r'''#!/bin/bash
# Trading Bot.app: finds the bot's Engine folder and starts it in the background.
APP="$(cd "$(dirname "$0")/../.." && pwd)"
SUPPORT="$HOME/Library/Application Support/Trading Bot"
ok() { [ -n "$1" ] && [ -f "$1/tradingbot/__init__.py" ]; }
ENGINE=""
for c in "$(dirname "$APP")/Engine" "$(cat "$SUPPORT/engine_path" 2>/dev/null)" "$(cat "$APP/Contents/Resources/engine_path" 2>/dev/null)"; do
  if ok "$c"; then ENGINE="$c"; break; fi
done
if [ -z "$ENGINE" ]; then
  ENGINE="$(osascript -e 'POSIX path of (choose folder with prompt "Where is your Trading Bot folder? Pick the folder called Engine.")' 2>/dev/null)"
  ENGINE="${ENGINE%/}"
  ok "$ENGINE" || { osascript -e 'display dialog "That folder does not contain the bot. Open Trading Bot again and pick the Engine folder." buttons {"OK"} with title "Trading Bot"' >/dev/null; exit 1; }
fi
mkdir -p "$SUPPORT" && printf '%s' "$ENGINE" > "$SUPPORT/engine_path"
mkdir -p "$ENGINE/logs"
# The bot must stay a child of this app: macOS ends an app's background jobs when the app quits.
# The app has no Dock icon of its own (LSUIElement); the dashboard opens in the browser.
exec /bin/bash "$ENGINE/tradingbot/run_background.sh" >> "$ENGINE/logs/bot.log" 2>&1 < /dev/null
'''

WIN_BAT = r'''@echo off
rem Double-click me (Windows). The first time this also adds "Trading Bot" to your Desktop and Start menu.
rem If Windows says "protected your PC": click "More info", then "Run anyway".
setlocal
set "HERE=%~dp0"
if not exist "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Trading Bot.lnk" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; foreach($d in @([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'))){ $l=$w.CreateShortcut((Join-Path $d 'Trading Bot.lnk')); $l.TargetPath='%HERE%Engine\Start Trading Bot.bat'; $l.WorkingDirectory='%HERE%Engine'; $l.IconLocation='%HERE%Engine\tradingbot\static\icon.ico'; $l.Save() }" >nul 2>nul
)
cd /d "%HERE%Engine"
call "Start Trading Bot.bat"
'''

README = f'''Trading Bot {__label__}
==================

MAC
1. Move this "Trading Bot" folder into your HOME folder (Finder > Go > Home).
   Not Desktop, Documents or Downloads: macOS blocks apps from running out of those.
   Keep the app and the Engine folder together.
2. Double-click "Trading Bot". The dashboard opens in your browser. No Terminal window.
   First time only: if macOS says it can't check the app, open System Settings >
   Privacy & Security, scroll down and click "Open Anyway".
3. To keep it handy: drag "Trading Bot" to your Dock.
4. To stop the bot: Shut down in the dashboard (click "Running" at the top).
5. Don't also open the old "Start Trading Bot.command": two copies keep replacing each other.

WINDOWS
1. Double-click "Trading Bot (Windows)". It adds Trading Bot to your Desktop and Start menu.

IPHONE
Open the bot's phone link in Safari, tap Share, then "Add to Home Screen".

Your settings, keys, trades and history live inside Engine. Updates install there by
themselves (Settings > Updates) and never touch your data.
Logs: Engine/logs/bot.log
'''


def copy_code(dst: Path):
    for root, dirs, files in os.walk(SRC):
        rel = Path(root).relative_to(SRC)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (rel == Path(".") and d in TOP_SKIP)]
        for f in files:
            if rel == Path(".") and f in USER_FILES:
                continue
            if f.endswith((".pyc", ".log")):
                continue
            out = dst / rel / f
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(root) / f, out)


def import_data(old: Path, engine: Path) -> list[str]:
    got = []
    for name in IMPORT:
        s = old / name
        if not s.exists():
            continue
        d = engine / name
        if s.is_dir():
            shutil.copytree(s, d, dirs_exist_ok=True)
        else:
            shutil.copy2(s, d)
        got.append(name)
    return got


def make_app(top: Path, engine: Path, embed: bool):
    app = top / "Trading Bot.app" / "Contents"
    (app / "MacOS").mkdir(parents=True, exist_ok=True)
    (app / "Resources").mkdir(parents=True, exist_ok=True)
    exe = app / "MacOS" / "TradingBot"
    exe.write_text(APP_SCRIPT)
    exe.chmod(0o755)
    shutil.copy2(SRC / "tradingbot" / "static" / "AppIcon.icns", app / "Resources" / "AppIcon.icns")
    if embed:  # remember where this install lives, in case the app is dragged to Applications
        (app / "Resources" / "engine_path").write_text(str(engine.resolve()))
    with open(app / "Info.plist", "wb") as f:
        plistlib.dump({
            "CFBundleName": "Trading Bot", "CFBundleDisplayName": "Trading Bot",
            "CFBundleIdentifier": "local.tradingbot.app", "CFBundleExecutable": "TradingBot",
            "CFBundleIconFile": "AppIcon", "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": __version__, "CFBundleVersion": __version__,
            "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True, "LSUIElement": True,
        }, f)


def build(out: Path, old: Path | None = None) -> Path:
    top = out / "Trading Bot"
    engine = top / "Engine"
    engine.mkdir(parents=True, exist_ok=True)
    copy_code(engine)
    for sh in ("Start Trading Bot.command", "tradingbot/run_background.sh"):
        p = engine / sh
        if p.exists():
            p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    make_app(top, engine, embed=old is not None)
    (top / "Trading Bot (Windows).bat").write_text(WIN_BAT.replace("\n", "\r\n"))
    (top / "Read me first.txt").write_text(README)
    if old:
        print("Brought over:", ", ".join(import_data(old, engine)) or "nothing")
    return top


def zip_dir(top: Path, zpath: Path):
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(top.rglob("*")):
            arc = str(Path(top.name) / p.relative_to(top))
            if p.is_dir():
                continue
            zi = zipfile.ZipInfo.from_file(p, arc)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (p.stat().st_mode & 0xFFFF) << 16  # keep the executable bits
            with open(p, "rb") as f:
                z.writestr(zi, f.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--zip", action="store_true")
    ap.add_argument("--import-from")
    a = ap.parse_args()
    out = Path(a.out).expanduser()
    top = build(out, Path(a.import_from).expanduser() if a.import_from else None)
    print("Built", top)
    if a.zip:
        z = out / f"Trading Bot {__label__}.zip"
        zip_dir(top, z)
        print("Zipped", z)


if __name__ == "__main__":
    main()

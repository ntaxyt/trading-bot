"""One-click updates from GitHub.

* Checks the bot's GitHub branch for a newer version (on start and every few hours).
* "Update now" downloads that version, keeps a backup of the current code in
  .backup/, copies the new code over the old, and restarts the bot.
* Your own files are never touched: settings, keys (.env), journal, paper and
  real-money state, prices, presets, achievements, phone access. Those aren't
  in the download at all, and they're also on a do-not-touch list below.
* A private repository needs a read-only GitHub key, saved in update.json.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

from . import safeio
from . import __label__, __version__
from .net import fetch

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "update.json"
REPO = "ntaxyt/trading-bot"
BRANCHES = ["claude/project-thread-1lseuq", "main"]
RESTART_CODE = 42
KEEP = {".env", "settings.toml", "ui.json", "presets.json", "profiles.json", "achievements.json", "copy_traders.json",
        "remote.json", "update.json", "push.json", "settings_backups", ".venv", "paper", "live", "journal", "data", "reports", ".backup", ".git", "logs",
        "update_pending.json", ".venv.broken", ".snapshots"}


def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def load() -> dict:
    d = safeio.read_json(FILE, {})
    return d if isinstance(d, dict) else {}


def save(d: dict):
    safeio.write_json(FILE, d)
    try:
        os.chmod(FILE, 0o600)
    except OSError:
        pass


def set_token(token: str):
    token = str(token or "").strip()
    if token and not re.fullmatch(r"(github_pat_|ghp_)[A-Za-z0-9_]{20,}", token):
        raise ValueError("That doesn't look like a GitHub key. It starts with github_pat_ .")
    d = load()
    d["token"] = token
    save(d)


def _headers():
    t = load().get("token")
    h = {"Accept": "application/vnd.github.raw+json", "X-GitHub-Api-Version": "2022-11-28"}
    if t:
        h["Authorization"] = f"Bearer {t}"
    return h


def _get(url, timeout=30, tries=3) -> bytes:
    """Download with a few quick retries, so one flaky moment doesn't show up as an error."""
    last: Exception | None = None
    for i in range(tries):
        try:
            return fetch(url, headers=_headers(), timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            last = exc
            if any(c in str(exc) for c in ("401", "403", "404")):
                break  # retrying won't help: access problem
            if i < tries - 1:
                time.sleep(1.5 * (i + 1))
    raise last  # type: ignore[misc]


def friendly_error(err: str) -> str:
    low = err.lower()
    if any(k in low for k in ("404", "401", "403")):
        return ("Couldn't see the bot's GitHub page. The repository is private, so the app needs a "
                "read-only GitHub key (Settings > Updates).") if not load().get("token") else \
               "GitHub refused the key. Make a new one in Settings > Updates."
    if "429" in low or "rate limit" in low:
        return "GitHub is limiting requests right now. It will try again in a few hours, or press Check again later."
    if any(k in low for k in ("timed out", "timeout", "name or service", "nodename", "unreachable", "connection",
                              "ssl", "certificate", "urlopen", "network")):
        return "Couldn't reach GitHub (internet or Wi-Fi hiccup). Your bot is fine and keeps running. Press Check again in a minute."
    return "Update check failed: " + err[:140]


def remote_version(branch: str) -> str:
    return remote_info(branch)[0]


def remote_info(branch: str) -> tuple[str, str | None]:
    """(version number, label like "V1.1") of the newest code on GitHub."""
    raw = _get(f"https://api.github.com/repos/{REPO}/contents/tradingbot/__init__.py?ref={branch}", 20)
    m = re.search(rb'__version__\s*=\s*"([^"]+)"', raw)
    if not m:
        raise RuntimeError("No version number found in the download.")
    lab = re.search(rb'__label__\s*=\s*"([^"]+)"', raw)
    return m.group(1).decode(), (lab.group(1).decode() if lab else None)


_state = {"checked": 0.0, "latest": None, "latest_label": None, "branch": None, "error": "", "busy": False}


def check(force=False) -> dict:
    if not force and time.time() - _state["checked"] < 3 * 3600:
        return status()
    _state["checked"] = time.time()
    err = ""
    for br in load().get("branches") or BRANCHES:
        try:
            ver, lab = remote_info(br)
            _state.update(latest=ver, latest_label=lab, branch=br, error="")
            return status()
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
    _state["error"] = friendly_error(err)[:220]
    if err:  # don't wait 3 hours to try again after a network failure: retry in 5 minutes
        _state["checked"] = time.time() - 3 * 3600 + 300
    return status()


def status() -> dict:
    latest = _state["latest"]
    return {"current": __version__, "latest": latest, "branch": _state["branch"], "error": _state["error"],
            "current_label": __label__, "latest_label": _state.get("latest_label") or (f"build {latest}" if latest else None),
            "available": bool(latest and vtuple(latest) > vtuple(__version__) and latest != load().get("bad_version")),
            "rolled_back": load().get("bad_version"), "busy": _state["busy"],
            "token_set": bool(load().get("token")), "checked": _state["checked"], "auto": auto_on()}


def _download(branch: str) -> bytes:
    return _get(f"https://api.github.com/repos/{REPO}/zipball/{branch}", 120)


def install(zip_bytes: bytes, root: Path = ROOT) -> str:
    """Copy the new code over the old one. Returns the new version. Keeps a backup."""
    z = zipfile.ZipFile(io.BytesIO(zip_bytes))
    names = z.namelist()
    top = names[0].split("/")[0] + "/"
    init = top + "tradingbot/__init__.py"
    if init not in names:
        raise RuntimeError("The download doesn't look like the trading bot.")
    new_ver = re.search(r'__version__\s*=\s*"([^"]+)"', z.read(init).decode()).group(1)
    # backup of the current code (not your data)
    bak = root / ".backup" / time.strftime(f"%Y%m%d-%H%M%S-v{__version__}")
    bak.mkdir(parents=True, exist_ok=True)
    added = []
    for name in names:
        rel = name[len(top):]
        if not rel or rel.endswith("/"):
            continue
        first = rel.split("/")[0]
        if first in KEEP or ".." in Path(rel).parts:
            continue
        dest = root / rel
        if dest.exists():
            (bak / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, bak / rel)
        else:
            added.append(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".new")
        tmp.write_bytes(z.read(name))
        info = z.getinfo(name)
        mode = (info.external_attr >> 16) & 0o777
        if mode:
            os.chmod(tmp, mode)
        elif rel.endswith(".command"):
            os.chmod(tmp, 0o755)
        os.replace(tmp, dest)  # new file, so a running launcher script keeps reading the old one
    olds = sorted((root / ".backup").iterdir())
    for o in olds[:-5]:  # keep the last 5 backups
        shutil.rmtree(o, ignore_errors=True)
    # Until the new version passes its health check, the supervisor can put this backup back.
    (root / "update_pending.json").write_text(json.dumps(
        {"from": __version__, "to": new_ver, "backup": str(bak), "added": added, "time": time.time(), "starts": 0}))
    return new_ver


def auto_on() -> bool:
    """Auto-updates are on unless you switched them off."""
    return load().get("auto", True) is not False


def set_auto(on: bool):
    d = load()
    d["auto"] = bool(on)
    save(d)


def _near_candle_close(now: float | None = None) -> bool:
    """True in the 10 minutes after a 4-hour candle closes (00, 04, 08... UTC), when the bot trades."""
    t = time.gmtime(now if now is not None else time.time())
    return t.tm_hour % 4 == 0 and t.tm_min < 10


def auto_tick(now: float | None = None) -> str | None:
    """Install a new version by itself if auto-updates are on. Returns the new version, or None."""
    if not auto_on() or _state["busy"] or _near_candle_close(now):
        return None
    if (ROOT / "update_pending.json").exists():  # the last update hasn't passed its health check yet
        return None
    if not status()["available"]:
        return None
    return update_now()


def update_now() -> str:
    st = check(force=True)
    if not st["available"]:
        raise ValueError(st["error"] or "You already have the latest version.")
    _state["busy"] = True
    try:
        return install(_download(st["branch"]))
    finally:
        _state["busy"] = False


def restart():
    """Start the new version. New launchers restart us when we exit with RESTART_CODE."""
    if os.environ.get("TRADINGBOT_LAUNCHER") == "loop":
        os._exit(RESTART_CODE)
    # Started by an older launcher: open the new launcher in a fresh window, then leave.
    import subprocess
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(ROOT / "Start Trading Bot.command")])
        elif sys.platform.startswith("win"):
            subprocess.Popen(["cmd", "/c", "start", "", str(ROOT / "Start Trading Bot.bat")], cwd=str(ROOT))
        else:
            os.execv(sys.executable, [sys.executable, "-m", "tradingbot", "start"])
    finally:
        os._exit(0)

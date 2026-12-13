"""Keep the computer awake while the bot runs, notice when it slept anyway, and ping an outside
watchdog (healthchecks.io) so your phone hears about it when the bot goes quiet.

What this can't do: if the Mac's lid is closed (with no external screen) or the battery runs out,
macOS sleeps no matter what an app asks. Only a cloud server avoids that.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import urllib.request

_proc = None
_state = {"active": False, "method": "", "error": ""}
_watch = {"last_ok": None, "last_error": "", "url": ""}
PING_EVERY = 300  # seconds; set the check's period to 5 minutes on healthchecks.io


def start(enabled: bool = True) -> dict:
    """Ask the OS not to sleep while this process lives."""
    global _proc
    stop()
    if not enabled:
        _state.update(active=False, method="", error="")
        return dict(_state)
    try:
        if sys.platform == "darwin":
            # -i idle sleep, -m disk sleep, -s system sleep (on power adapter); -w: ends when the bot ends
            _proc = subprocess.Popen(["caffeinate", "-ims", "-w", str(os.getpid())],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _state.update(active=True, method="caffeinate", error="")
        elif os.name == "nt":
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
            ok = ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
            _state.update(active=bool(ok), method="SetThreadExecutionState", error="" if ok else "Windows refused")
        else:
            _state.update(active=False, method="", error="Not supported on this system")
    except Exception as exc:  # noqa: BLE001
        _state.update(active=False, error=str(exc)[:120])
    return dict(_state)


def stop():
    global _proc
    if _proc and _proc.poll() is None:
        try:
            _proc.terminate()
        except Exception:  # noqa: BLE001
            pass
    _proc = None
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        except Exception:  # noqa: BLE001
            pass


def status() -> dict:
    if _proc is not None and _proc.poll() is not None:
        _state.update(active=False, error="caffeinate stopped")
    return dict(_state)


# ----------------------------------------------------------------- sleep detection
class SleepWatch:
    """Notices when the computer was asleep: wall-clock time jumps much more than the loop slept."""

    def __init__(self, step: float = 20, slack: float = 90):
        self.step, self.slack = step, slack
        self.last = time.time()

    def check(self, now: float | None = None) -> float:
        """Seconds the computer was away since the last check (0 if it wasn't)."""
        now = time.time() if now is None else now
        gap = now - self.last
        self.last = now
        return gap if gap > self.step + self.slack else 0.0


def away_text(seconds: float, ended: float | None = None) -> str:
    ended = time.time() if ended is None else ended
    start = time.strftime("%H:%M", time.localtime(ended - seconds))
    end = time.strftime("%H:%M", time.localtime(ended))
    m = int(seconds // 60)
    dur = f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"
    return (f"Your computer was asleep or offline for {dur} ({start} to {end}). "
            "The bot couldn't watch the market then. Real-money trades kept their stop losses on Bybit; "
            "paper trades caught up when it woke.")


# ----------------------------------------------------------------- outside watchdog
def ping(url: str, suffix: str = "", timeout: float = 10) -> tuple[bool, str]:
    url = (url or "").strip()
    if not url:
        return False, "No watchdog link saved."
    if not url.startswith("https://"):
        return False, "The watchdog link should start with https://"
    from . import net
    try:
        req = urllib.request.Request(url.rstrip("/") + suffix, headers={"User-Agent": "trading-bot"})
        with urllib.request.urlopen(req, timeout=timeout, context=net._CTX) as r:
            ok = 200 <= r.status < 300
        _watch.update(last_ok=time.time() if ok else _watch["last_ok"], last_error="" if ok else f"HTTP {r.status}", url=url)
        return ok, "" if ok else f"HTTP {r.status}"
    except Exception as exc:  # noqa: BLE001
        _watch.update(last_error=str(exc)[:120], url=url)
        return False, str(exc)[:120]


def watch_status() -> dict:
    return dict(_watch)


def ping_loop(get_url):
    """Background: ping the watchdog every 5 minutes while the bot is alive."""
    while True:
        try:
            u = get_url()
            if u:
                ping(u)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(PING_EVERY)

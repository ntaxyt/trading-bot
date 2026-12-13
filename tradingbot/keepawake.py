"""Keep the computer awake while the bot runs, notice when it slept anyway, and ping an outside
watchdog (healthchecks.io) so your phone hears about it when the bot goes quiet.

What this can't do: if the Mac's lid is closed (with no external screen) or the battery runs out,
macOS sleeps no matter what an app asks. Only a cloud server avoids that.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

_proc = None
_state = {"active": False, "method": "", "error": "", "screen": False}
_watch = {"last_ok": None, "last_error": "", "url": ""}
PING_EVERY = 300  # seconds; set the check's period to 5 minutes on healthchecks.io


def start(enabled: bool = True, screen: bool = False) -> dict:
    """Ask the OS not to sleep while this process lives."""
    global _proc
    stop()
    if not enabled:
        _state.update(active=False, method="", error="")
        return dict(_state)
    try:
        if sys.platform == "darwin":
            # -i idle sleep, -m disk sleep, -s system sleep (on power adapter); -w: ends when the bot ends
            # -d also keeps the screen on
            _proc = subprocess.Popen(["caffeinate", "-imsd" if screen else "-ims", "-w", str(os.getpid())],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _state.update(active=True, method="caffeinate", error="", screen=bool(screen))
        elif os.name == "nt":
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_AWAYMODE_REQUIRED = 0x80000000, 0x00000001, 0x00000040
            ES_DISPLAY_REQUIRED = 0x00000002
            ok = ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
                                                               | (ES_DISPLAY_REQUIRED if screen else 0))
            _state.update(active=bool(ok), method="SetThreadExecutionState", error="" if ok else "Windows refused",
                          screen=bool(screen) and bool(ok))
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
    out = dict(_state)
    out["verified"] = verify() if out["active"] else False
    return out


def assertion_held(text: str, pid: int) -> bool:
    """Does `pmset -g assertions` show our caffeinate holding the 'don't idle-sleep' assertion?"""
    for line in text.splitlines():
        if f"pid {pid}(" in line and "PreventUserIdleSystemSleep" in line:
            return True
    return False


def verify() -> bool | None:
    """Ask macOS whether the keep-awake request is really in force. None if we can't tell."""
    if sys.platform != "darwin" or _proc is None:
        return None
    try:
        r = subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True, timeout=5)
        return assertion_held(r.stdout, _proc.pid)
    except Exception:  # noqa: BLE001
        return None


# ----------------------------------------------------------------- sleep detection
class SleepWatch:
    """Notices when the computer was asleep.

    On macOS the monotonic clock stops while the machine sleeps but the wall clock keeps going,
    so the difference between the two is the time spent asleep, however slow the bot's own work is.
    """

    def __init__(self, step: float = 20, slack: float = 90):
        self.step, self.slack = step, slack
        self.last = time.time()
        self.last_mono = time.monotonic()

    def check(self, now: float | None = None, mono: float | None = None) -> float:
        """Seconds the computer was away since the last check (0 if it wasn't)."""
        now = time.time() if now is None else now
        mono = time.monotonic() if mono is None else mono
        gap = (now - self.last) - (mono - self.last_mono)
        self.last, self.last_mono = now, mono
        return gap if gap > self.slack else 0.0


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


# ----------------------------------------------------------------- battery and lid
def parse_pmset_batt(text: str) -> dict:
    """Parse `pmset -g batt` output."""
    import re
    out = {"known": False, "on_battery": False, "percent": None, "charging": False, "remaining": ""}
    if not text:
        return out
    out["on_battery"] = "Battery Power" in text
    m = re.search(r"(\d+)%;\s*([a-zA-Z ]+);\s*([^\s]+)?", text)
    if m:
        out["known"] = True
        out["percent"] = int(m.group(1))
        state = m.group(2).strip().lower()
        out["charging"] = state in ("charging", "charged", "finishing charge")
        rem = (m.group(3) or "").strip()
        out["remaining"] = rem if re.match(r"^\d+:\d\d$", rem) and rem != "0:00" else ""
    elif "AC Power" in text or "Battery Power" in text:
        out["known"] = True  # desktop Mac or no battery details
    return out


def battery() -> dict:
    """Is the computer on battery, and how full is it?"""
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5)
            return parse_pmset_batt(r.stdout)
        if os.name == "nt":
            import ctypes

            class SPS(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                            ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            st = SPS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                pct = st.BatteryLifePercent & 0xFF
                return {"known": True, "on_battery": st.ACLineStatus == 0, "percent": None if pct == 255 else pct,
                        "charging": bool(st.BatteryFlag & 8), "remaining": ""}
    except Exception:  # noqa: BLE001
        pass
    return {"known": False, "on_battery": False, "percent": None, "charging": False, "remaining": ""}


def lid_override() -> bool | None:
    """macOS only: is 'never sleep, even with the lid closed' (pmset disablesleep) on? None elsewhere."""
    if sys.platform != "darwin":
        return None
    try:
        r = subprocess.run(["pmset", "-g"], capture_output=True, text=True, timeout=5)
        for line in r.stdout.splitlines():
            if "SleepDisabled" in line:
                return line.split()[-1] == "1"
        return False
    except Exception:  # noqa: BLE001
        return None


SUDOERS_FILE = "/etc/sudoers.d/tradingbot-pmset"
PMSET = "/usr/bin/pmset"


def sudoers_rule(user: str) -> str:
    """Lets this user flip only `pmset -a disablesleep 0|1` without a password, so the phone can do it."""
    import re
    if not re.fullmatch(r"[A-Za-z0-9._-]+", user or ""):
        raise ValueError("unusual user name")
    return (f"# Trading Bot: switch 'Always on' without a password (only this command)\n"
            f"{user} ALL=(root) NOPASSWD: {PMSET} -a disablesleep 0, {PMSET} -a disablesleep 1\n")


def _quick_set(on: bool) -> bool:
    """Try without a password (works after the one-time setup)."""
    try:
        r = subprocess.run(["sudo", "-n", PMSET, "-a", "disablesleep", "1" if on else "0"],
                           capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def can_switch_without_password() -> bool:
    return sys.platform == "darwin" and os.path.exists(SUDOERS_FILE)


def set_lid_override(on: bool, allow_prompt: bool = True) -> tuple[bool, str]:
    """Turn macOS 'never sleep, even with the lid closed' on/off.

    The first time, macOS asks for the Mac's password in its own window; that also installs a tiny rule
    so later switches (also from the phone) need no password."""
    if sys.platform != "darwin":
        return False, "This switch only exists on a Mac."
    if _quick_set(on):
        return (lid_override() == on), ""
    if not allow_prompt:
        return False, ("The first time, switch it on from the Mac itself: macOS asks for your Mac password once. "
                       "After that you can switch it from your phone too.")
    import getpass
    import tempfile
    try:
        rule = sudoers_rule(getpass.getuser())
    except ValueError:
        rule = ""
    parts = []
    if rule:
        fd, tmp = tempfile.mkstemp(prefix="tradingbot-pmset-")
        with os.fdopen(fd, "w") as f:
            f.write(rule)
        parts.append(f"/usr/sbin/visudo -cf {tmp} && /usr/bin/install -m 0440 -o root -g wheel {tmp} {SUDOERS_FILE}")
    parts.append(f"{PMSET} -a disablesleep {1 if on else 0}")
    cmd = " ; ".join(parts)
    script = (f'do shell script "{cmd}" with administrator privileges '
              f'with prompt "Trading Bot wants to keep your Mac awake with the lid closed."')
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return False, "The password window timed out, so nothing changed."
    finally:
        if rule:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "-128" in err or "cancel" in err.lower():
            return False, "You cancelled the password window, so nothing changed."
        return False, err[:160] or "macOS refused."
    return (lid_override() == on), ""


class BatteryWatch:
    """Warns once when the computer switches to battery, and again when it gets low."""

    def __init__(self, low: int = 20):
        self.low, self.was_batt, self.warned_low = low, False, False

    def check(self, b: dict) -> str:
        if not b.get("known"):
            return ""
        msg = ""
        if b["on_battery"] and not self.was_batt:
            pct = f" ({b['percent']}%)" if b.get("percent") is not None else ""
            msg = (f"Your computer is on battery{pct}. Keep the lid open (closing it makes it sleep) "
                   "and plug it in when you can: when the battery runs out, the bot stops."
                   if not b.get("lid") else
                   f"Your computer is on battery{pct} and set to stay awake with the lid closed. "
                   "Keep it out of bags (heat) and plug it in when you can.")
        if b["on_battery"] and b.get("percent") is not None and b["percent"] <= self.low and not self.warned_low:
            self.warned_low = True
            msg = f"Battery low: {b['percent']}%. Plug your computer in or the bot will stop soon."
        if not b["on_battery"]:
            self.warned_low = False
        self.was_batt = b["on_battery"]
        return msg

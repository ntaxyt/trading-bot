"""Self-repair: keeps the bot running and fixes what it can by itself.

Uses only Python's standard library, so it still works when the bot's own Python setup
(.venv) is broken. Run by the launchers as:  python -m tradingbot.selfheal supervise

What it covers (every repair is written to logs/repairs.jsonl in plain words; the app shows
them in the Health check panel, as a toast and on Telegram):
* Crash: the supervisor starts the bot again (with a growing pause if it keeps crashing).
* Freeze: if the dashboard stops answering, the frozen bot is stopped and started again.
* Watchdog: an optional login item (macOS launchd agent / Windows scheduled task) that keeps
  the supervisor itself running and starts the bot when you log in.
* Broken .venv or missing packages: reinstalled, or the .venv is rebuilt from scratch.
* Failed update: if the new version doesn't pass its health check, the previous one comes back.
* Runaway logs / low disk: logs are rotated and old leftovers removed.
* Stale lock: a lock left by a crashed supervisor is cleared.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
LABEL = "com.tradingbot.engine"
WIN_TASK = "Trading Bot watchdog"
RESTART_CODE = 42      # updater: start the new version
HANG_CODE = 75         # the bot noticed it was frozen
UNCONFIRMED_CODE = 76  # a new version didn't pass its health check in time
LOG_MAX = 5 * 1024 * 1024
LOG_KEEP = 3
EVENTS_KEEP = 300


def _logs(root: Path) -> Path:
    d = Path(root) / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ repair log
def log(text: str, ok: bool = True, root: Path = ROOT) -> dict:
    """Write one repair, in plain words, to logs/repairs.jsonl (kept short)."""
    ev = {"t": _now(), "ok": bool(ok), "text": str(text)}
    f = _logs(root) / "repairs.jsonl"
    try:
        lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
        try:
            ev["n"] = int(json.loads(lines[-1]).get("n", 0)) + 1 if lines else 1
        except (ValueError, AttributeError):
            ev["n"] = len(lines) + 1
        lines = (lines + [json.dumps(ev)])[-EVENTS_KEEP:]
        tmp = f.with_name(f".repairs.{os.getpid()}.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, f)
    except OSError:
        pass
    print(f"[{ev['t']}] {'✓' if ok else '✕'} {text}", flush=True)
    return ev


def events(root: Path = ROOT) -> list[dict]:
    f = Path(root) / "logs" / "repairs.jsonl"
    out = []
    try:
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                ev = json.loads(line)
                if isinstance(ev, dict) and "text" in ev:
                    out.append(ev)
            except ValueError:
                continue
    except OSError:
        pass
    return out


def recent(n: int = 8, root: Path = ROOT) -> list[dict]:
    return events(root)[-n:][::-1]


def unannounced(root: Path = ROOT) -> list[dict]:
    """Repairs not yet shown to you (for example ones the supervisor did while the app was down)."""
    seen_f = Path(root) / "logs" / ".repairs_seen"
    evs = events(root)
    try:
        seen = json.loads(seen_f.read_text())
    except (OSError, ValueError):
        seen = {}
    last = seen.get("n") if isinstance(seen, dict) else None
    new = [e for e in evs if int(e.get("n", 0)) > int(last)] if last is not None else evs[-5:]
    if evs:
        try:
            seen_f.write_text(json.dumps({"n": int(evs[-1].get("n", 0))}))
        except OSError:
            pass
    return new


# ------------------------------------------------------------------ crash marker
def _alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if sys.platform.startswith("win"):
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, timeout=10).stdout
            return str(pid) in out
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def mark_start(root: Path = ROOT, pid: int | None = None, version: str = "") -> dict | None:
    """Note that the bot is running. Returns the previous run's record if it did NOT stop cleanly
    (a crash, freeze, power cut or force-quit), else None."""
    f = _logs(root) / "bot.pid"
    prev = None
    try:
        prev = json.loads(f.read_text())
    except (OSError, ValueError):
        pass
    pid = pid or os.getpid()
    unclean = bool(prev) and not prev.get("clean") and prev.get("pid") != pid and not _alive(int(prev.get("pid") or 0))
    try:
        f.write_text(json.dumps({"pid": pid, "started": _now(), "clean": False, "version": version}))
    except OSError:
        pass
    return prev if unclean else None


def mark_clean(root: Path = ROOT):
    f = Path(root) / "logs" / "bot.pid"
    try:
        d = json.loads(f.read_text())
        if d.get("pid") == os.getpid():
            d.update(clean=True, stopped=_now())
            f.write_text(json.dumps(d))
    except (OSError, ValueError):
        pass


def request_stop(root: Path = ROOT):
    """You pressed Quit: the supervisor must not start the bot again until you open it."""
    try:
        (_logs(root) / "stopped_by_user").write_text(_now())
    except OSError:
        pass


def stop_requested(root: Path = ROOT) -> bool:
    return (Path(root) / "logs" / "stopped_by_user").exists()


def clear_stop(root: Path = ROOT):
    try:
        (Path(root) / "logs" / "stopped_by_user").unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ freeze guard (inside the bot)
class Heartbeat:
    """The bot's main loop beats this every ~20 s; if it stops, the loop is frozen."""
    def __init__(self):
        self.last = time.monotonic()
        self.count = 0

    def beat(self):
        self.last = time.monotonic()
        self.count += 1

    def age(self) -> float:
        return time.monotonic() - self.last


def hang_guard(hb: Heartbeat, limit: float = 900, every: float = 30, root: Path = ROOT,
               exit_fn=os._exit, sleep=time.sleep, rounds: int | None = None):
    """Background thread: if the main loop hasn't beaten for `limit` seconds, leave with HANG_CODE
    so the supervisor starts a fresh copy. Exchange-side stop losses stay in place meanwhile."""
    n = 0
    while rounds is None or n < rounds:
        n += 1
        sleep(every)
        if hb.age() > limit:
            log(f"The bot's main loop froze for {int(hb.age() // 60)} minutes, so it was restarted. "
                "Open trades kept their stop losses on the exchange.", ok=True, root=root)
            mark_clean(root)  # the restart is on purpose; the supervisor logs it
            exit_fn(HANG_CODE)
            return


# ------------------------------------------------------------------ logs and disk
def rotate_logs(root: Path = ROOT, max_bytes: int = LOG_MAX, keep: int = LOG_KEEP) -> list[str]:
    """Copy a too-big log aside and empty it in place (works while the bot keeps writing to it)."""
    done = []
    for f in sorted(_logs(root).glob("*.log")):
        try:
            if f.stat().st_size <= max_bytes:
                continue
            for i in range(keep - 1, 0, -1):
                a = f.with_name(f"{f.name}.{i}")
                if a.exists():
                    os.replace(a, f.with_name(f"{f.name}.{i + 1}"))
            with open(f, "rb") as src:  # keep only the newest part
                src.seek(max(0, f.stat().st_size - max_bytes // 2))
                tail = src.read()
            f.with_name(f.name + ".1").write_bytes(tail)
            with open(f, "r+b") as w:
                w.truncate(0)
            done.append(f.name)
        except OSError:
            continue
    for f in _logs(root).glob("*.log.*"):
        try:
            if int(f.name.rsplit(".", 1)[1]) > keep:
                f.unlink()
        except (ValueError, OSError):
            pass
    if done:
        log(f"Log files were getting big ({', '.join(done)}), so older lines were moved aside.", root=root)
    return done


def disk_free(root: Path = ROOT) -> int:
    try:
        return shutil.disk_usage(root).free
    except OSError:
        return -1


def free_space(root: Path = ROOT, low: int = 1024 ** 3, usage=None) -> int:
    """When the disk is nearly full, remove the bot's own leftovers. Returns bytes freed."""
    root = Path(root)
    free = (usage or shutil.disk_usage)(root).free
    if free >= low:
        return 0
    freed = 0

    def rm(p: Path):
        nonlocal freed
        try:
            size = sum(x.stat().st_size for x in p.rglob("*") if x.is_file()) if p.is_dir() else p.stat().st_size
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            freed += size
        except OSError:
            pass
    for p in (root / "logs").glob("*.log.*"):
        rm(p)
    backups = sorted((root / ".backup").glob("*")) if (root / ".backup").exists() else []
    for p in backups[:-2]:  # keep the 2 newest code backups (needed for rolling back)
        rm(p)
    for p in root.glob(".venv.broken*"):
        rm(p)
    for p in list(root.glob("*.damaged")) + list(root.glob("*/*.damaged")):
        if time.time() - p.stat().st_mtime > 7 * 86400:
            rm(p)
    log(f"The disk was nearly full ({free / 1024 ** 3:.1f} GB free). Removed old bot leftovers "
        f"({freed / 1024 ** 2:.0f} MB).", ok=freed > 0, root=root)
    return freed


# ------------------------------------------------------------------ Python environment (.venv)
IMPORT_NAMES = {"scikit-learn": "sklearn", "pyyaml": "yaml", "beautifulsoup4": "bs4", "pillow": "PIL"}


def venv_python(root: Path = ROOT) -> Path:
    v = Path(root) / ".venv"
    return v / "Scripts" / "python.exe" if sys.platform.startswith("win") else v / "bin" / "python"


def import_names(root: Path = ROOT) -> list[str]:
    out = []
    try:
        for line in (Path(root) / "requirements.txt").read_text().splitlines():
            line = line.split("#")[0].strip()
            if not line:
                continue
            name = line.replace(">", "=").replace("<", "=").replace("~", "=").replace("!", "=").split("=")[0].split("[")[0].strip().lower()
            if name and name != "pytest":
                out.append(IMPORT_NAMES.get(name, name.replace("-", "_")))
    except OSError:
        pass
    return out


def venv_problem(root: Path = ROOT, run=subprocess.run) -> str | None:
    """None if the bot's Python works and has every package; else a short reason."""
    py = venv_python(root)
    if not py.exists():
        return "missing"
    try:
        r = run([str(py), "-c", "import " + ", ".join(import_names(root) or ["json"])],
                capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"Python won't run ({str(exc)[:80]})"
    if r.returncode != 0:
        last = ((r.stderr or "").strip().splitlines() or ["unknown error"])[-1]
        return last[:160]
    return None


def _pip(root: Path, run) -> bool:
    py = str(venv_python(root))
    try:
        run([py, "-m", "pip", "install", "--upgrade", "pip"], capture_output=True, text=True, timeout=600)
        r = run([py, "-m", "pip", "install", "-r", str(Path(root) / "requirements.txt")],
                capture_output=True, text=True, timeout=1800)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ensure_venv(root: Path = ROOT, base_python: str = sys.executable, run=subprocess.run) -> bool:
    """Make sure .venv works and has every package: reinstall, or rebuild it when it's broken."""
    root = Path(root)
    venv = root / ".venv"
    stamp = venv / ".installed"
    req = root / "requirements.txt"
    first = not venv_python(root).exists() and not venv.exists()
    problem = venv_problem(root, run)
    outdated = not stamp.exists() or (req.exists() and req.stat().st_mtime > stamp.stat().st_mtime)
    if problem is None and not outdated:
        return True
    if first:
        print("First start: setting things up (2-5 minutes, only once)...", flush=True)
    if problem not in (None, "missing") or outdated:
        # The Python itself still runs? Then reinstalling the packages is enough.
        runs = False
        try:
            runs = run([str(venv_python(root)), "-c", "pass"], capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
        if runs and _pip(root, run) and venv_problem(root, run) is None:
            stamp.touch()
            if problem:
                log(f"Some of the bot's tools were missing or damaged ({problem}). Reinstalled them.", root=root)
            return True
    # Rebuild from scratch (keep the broken one aside once, in case it's needed).
    if venv.exists():
        aside = root / ".venv.broken"
        shutil.rmtree(aside, ignore_errors=True)
        try:
            os.replace(venv, aside)
        except OSError:
            shutil.rmtree(venv, ignore_errors=True)
    try:
        ok = run([base_python, "-m", "venv", str(venv)], capture_output=True, text=True, timeout=600).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    ok = ok and _pip(root, run) and venv_problem(root, run) is None
    if ok:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        shutil.rmtree(root / ".venv.broken", ignore_errors=True)
    if not first:
        log("The bot's Python setup was broken" + (f" ({problem})" if problem and problem != "missing" else "")
            + (". Rebuilt it from scratch." if ok else ". Rebuilding failed: check the internet and open the bot again."),
            ok=ok, root=root)
    return ok


# ------------------------------------------------------------------ failed update: roll back
PENDING = "update_pending.json"


def pending_update(root: Path = ROOT) -> dict | None:
    try:
        d = json.loads((Path(root) / PENDING).read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def note_start(root: Path = ROOT) -> dict | None:
    """Supervisor, before each start: count tries of a new version that hasn't passed its check yet."""
    d = pending_update(root)
    if d is None:
        return None
    d["starts"] = int(d.get("starts", 0)) + 1
    (Path(root) / PENDING).write_text(json.dumps(d))
    return d


def confirm_update(root: Path = ROOT) -> dict | None:
    """The new version passed its health check: keep it."""
    d = pending_update(root)
    if d is None:
        return None
    try:
        (Path(root) / PENDING).unlink()
    except OSError:
        pass
    log(f"Update to version {d.get('to')} installed and passed its health check.", root=root)
    return d


def rollback(root: Path = ROOT) -> bool:
    """Put the previous version's code back (your settings, keys and history are never touched)."""
    root = Path(root)
    d = pending_update(root)
    if not d:
        return False
    bak = Path(d.get("backup") or "")
    if not bak.is_dir():
        log(f"Version {d.get('to')} didn't start properly and its backup is missing, so it couldn't be undone. "
            "Reinstall the bot from GitHub if this keeps happening.", ok=False, root=root)
        (root / PENDING).unlink(missing_ok=True)
        return False
    for rel in d.get("added") or []:  # files the update added
        p = root / rel
        if ".." not in Path(rel).parts and p.is_file():
            p.unlink(missing_ok=True)
    for f in bak.rglob("*"):
        if f.is_file() and f.name != "added.json":
            dest = root / f.relative_to(bak)
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".rollback")
            shutil.copy2(f, tmp)
            os.replace(tmp, dest)
    (root / PENDING).unlink(missing_ok=True)
    try:  # don't offer the bad version again
        uf = root / "update.json"
        u = json.loads(uf.read_text()) if uf.exists() else {}
        u["bad_version"] = d.get("to")
        uf.write_text(json.dumps(u, indent=1))
    except (OSError, ValueError):
        pass
    log(f"The update to version {d.get('to')} didn't pass its health check, so the bot went back to "
        f"version {d.get('from')} by itself. Nothing of yours was changed.", ok=True, root=root)
    return True


def check_rollback(root: Path = ROOT, max_starts: int = 2) -> bool:
    d = pending_update(root)
    if d and int(d.get("starts", 0)) >= max_starts:
        return rollback(root)
    return False


# ------------------------------------------------------------------ is the bot alive?
def hello(port: int = PORT, timeout: float = 5) -> dict | None:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/hello", timeout=timeout) as r:
            d = json.loads(r.read())
            return d if d.get("app") == "trading-bot" else None
    except Exception:  # noqa: BLE001
        return None


def port_owner(port: int) -> int | None:
    if sys.platform.startswith("win"):
        return None
    try:
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                             capture_output=True, text=True, timeout=10).stdout.split()
        return int(out[0]) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def is_bot_process(pid: int) -> bool:
    if not pid or sys.platform.startswith("win"):
        return False
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout
        return "tradingbot" in cmd
    except (OSError, subprocess.SubprocessError):
        return False


def stop_pid(pid: int, wait: float = 10) -> bool:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return not _alive(pid)
    end = time.time() + wait
    while time.time() < end:
        if not _alive(pid):
            return True
        time.sleep(0.25)
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except OSError:
        pass
    time.sleep(0.5)
    return not _alive(pid)


# ------------------------------------------------------------------ supervisor
def _lock(root: Path) -> Path:
    return _logs(root) / "supervisor.pid"


def take_lock(root: Path = ROOT) -> bool:
    """One supervisor per bot folder. A lock left by a crashed supervisor is cleared."""
    f = _lock(root)
    try:
        pid = int(json.loads(f.read_text()).get("pid", 0))
    except (OSError, ValueError, AttributeError):
        pid = 0
    if pid and pid != os.getpid() and _alive(pid):
        return False
    if pid and pid != os.getpid():
        log("Cleared a lock left behind by a supervisor that had stopped.", root=root)
    f.write_text(json.dumps({"pid": os.getpid(), "started": _now()}))
    return True


def release_lock(root: Path = ROOT):
    try:
        f = _lock(root)
        if json.loads(f.read_text()).get("pid") == os.getpid():
            f.unlink()
    except (OSError, ValueError):
        pass


def after_exit(code: int, crashes: list[float], now: float, window: float = 900, limit: int = 5):
    """What to do when the bot process ends: ('restart'|'stop'|'watch'|'pause', wait seconds, message)."""
    if code == RESTART_CODE:
        return "restart", 0, ""
    if code == 0:
        return "watch", 0, ""
    crashes[:] = [t for t in crashes if now - t < window] + [now]
    why = {HANG_CODE: "it had frozen", UNCONFIRMED_CODE: "the new version didn't pass its health check"}.get(
        code, f"it stopped unexpectedly (code {code})")
    if len(crashes) >= limit:
        return "pause", window, (f"The bot crashed {len(crashes)} times in {int(window // 60)} minutes. Waiting "
                                 f"{int(window // 60)} minutes before trying again. Open trades keep their stop losses.")
    wait = min(120, 5 * 2 ** (len(crashes) - 1))
    return "restart", wait, f"Restarted the bot because {why}. Open trades kept their stop losses on the exchange."


def supervise(root: Path = ROOT, port: int = PORT, daemon: bool = False, console: bool = False,
              open_browser: bool = False, child_cmd: list[str] | None = None, base_python: str = sys.executable,
              alive=None, sleep=time.sleep, check_every: float = 30, warmup: float = 180, hang_limit: int = 5,
              max_rounds: int | None = None, prestart=True) -> int:
    """Keep the bot running. Started by the launchers, and by the watchdog login item (daemon=True)."""
    root = Path(root)
    alive = alive or (lambda: hello(port) is not None)
    if not daemon:
        clear_stop(root)  # you opened the bot: you want it running
    while not take_lock(root):
        if not daemon:  # another supervisor already looks after it: just show the dashboard
            if open_browser:
                for _ in range(60):
                    if alive():
                        break
                    sleep(1)
                import webbrowser
                webbrowser.open(f"http://127.0.0.1:{port}/")
            return 0
        sleep(30)
    stopping = {"now": False}

    def _term(*_):
        stopping["now"] = True
    try:
        signal.signal(signal.SIGTERM, _term)
    except (ValueError, OSError):
        pass
    crashes: list[float] = []
    env = dict(os.environ, TRADINGBOT_LAUNCHER="loop", TRADINGBOT_SUPERVISED="1", PYTHONUTF8="1", PYTHONUNBUFFERED="1",
               TRADINGBOT_PORT=str(port))
    first, rounds = True, 0
    try:
        while not stopping["now"] and (max_rounds is None or rounds < max_rounds):
            rounds += 1
            if stop_requested(root):
                sleep(5)
                continue
            if alive():  # a bot is already running (started some other way): just watch it
                misses = 0
                while not stopping["now"] and not stop_requested(root):
                    sleep(check_every)
                    if alive():
                        misses = 0
                        continue
                    misses += 1
                    pid = port_owner(port)
                    if pid is None:
                        log("The bot had stopped. Started it again.", root=root)
                        env["TRADINGBOT_RESTARTED"] = "1"  # already reported
                        break
                    if misses >= hang_limit and is_bot_process(pid):
                        stop_pid(pid)
                        log("The bot had frozen (the dashboard stopped answering), so it was restarted. "
                            "Open trades kept their stop losses on the exchange.", root=root)
                        env["TRADINGBOT_RESTARTED"] = "1"
                        break
                continue
            if prestart:
                try:
                    check_rollback(root)
                    rotate_logs(root)
                    free_space(root)
                    if child_cmd is None and not ensure_venv(root, base_python):
                        sleep(300)
                        continue
                except Exception as exc:  # noqa: BLE001  never let a repair step stop the bot
                    print(f"(self-repair step failed: {exc})", flush=True)
                note_start(root)
            cmd = child_cmd or [str(venv_python(root)), "-m", "tradingbot", "start"] + \
                ([] if (open_browser and first) else ["--no-browser"])
            out = None if console else open(_logs(root) / "bot.log", "ab", buffering=0)
            started = time.monotonic()
            try:
                child = subprocess.Popen(cmd, cwd=str(root), env=env, stdout=out, stderr=subprocess.STDOUT if out else None)
            except OSError as exc:
                log(f"Couldn't start the bot ({exc}). Trying again in a minute.", ok=False, root=root)
                sleep(60)
                continue
            first = False
            misses = 0
            next_check = started + warmup
            while child.poll() is None:
                time.sleep(min(1.0, check_every))
                if stopping["now"]:
                    break  # leave the bot running; the next supervisor picks it up
                if time.monotonic() < next_check:
                    continue
                next_check = time.monotonic() + check_every
                if alive():
                    misses = 0
                    continue
                misses += 1
                if misses >= hang_limit:  # running but not answering: frozen
                    child.terminate()
                    try:
                        child.wait(10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                    break
            if stopping["now"] and child.poll() is None:
                break
            code = child.wait()
            if out:
                out.close()
            if misses >= hang_limit:
                code = HANG_CODE
            if code == 0 and not stop_requested(root) and not alive():
                if time.monotonic() - started > 15:
                    code = 1  # it ended by itself without you pressing Quit: treat it as a crash
                else:
                    sleep(check_every)  # it found the port busy: look again shortly
            action, wait, msg = after_exit(code, crashes, time.time())
            if msg:
                log(msg, ok=action != "pause", root=root)
            env["TRADINGBOT_RESTARTED"] = "1"
            if wait:
                sleep(wait)
    finally:
        release_lock(root)
    return 0


# ------------------------------------------------------------------ watchdog login item
def agent_path(home: Path | None = None) -> Path:
    return Path(home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def agent_plist(engine: Path) -> str:
    e = str(Path(engine))
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>{esc(e)}/tradingbot/run_background.sh</string><string>--daemon</string></array>
  <key>WorkingDirectory</key><string>{esc(e)}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>{esc(e)}/logs/supervisor.log</string>
  <key>StandardErrorPath</key><string>{esc(e)}/logs/supervisor.log</string>
</dict>
</plist>
"""


def _gui_domain() -> str:
    # launchd's per-user domain. os.getuid only exists on Mac/Linux; tests run the Mac path on Windows too.
    return f"gui/{os.getuid() if hasattr(os, 'getuid') else 501}"


def watchdog_status(home: Path | None = None, platform: str = sys.platform, run=subprocess.run) -> dict:
    if platform == "darwin":
        return {"supported": True, "on": agent_path(home).exists()}
    if platform.startswith("win"):
        try:
            on = run(["schtasks", "/Query", "/TN", WIN_TASK], capture_output=True, text=True, timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            on = False
        return {"supported": True, "on": on}
    return {"supported": False, "on": False}


def watchdog_install(engine: Path = ROOT, home: Path | None = None, platform: str = sys.platform,
                     run=subprocess.run, base_python: str = sys.executable) -> str:
    engine = Path(engine)
    if platform == "darwin":
        p = agent_path(home)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(agent_plist(engine))
        except PermissionError:
            raise RuntimeError(
                "macOS won't let the bot write to your LaunchAgents folder: another app's installer made it "
                "owned by the system. Fix it once: open Terminal, run  sudo chown $USER ~/Library/LaunchAgents  "
                "and type your Mac password, then tap Turn on again.") from None
        _logs(engine)
        dom = _gui_domain()
        run(["launchctl", "bootout", f"{dom}/{LABEL}"], capture_output=True, timeout=20)
        r = run(["launchctl", "bootstrap", dom, str(p)], capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            r = run(["launchctl", "load", "-w", str(p)], capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            raise RuntimeError("macOS didn't accept the watchdog: " + ((r.stderr or "").strip()[:160] or "unknown reason"))
        log("Watchdog turned on: if the bot crashes or freezes it is started again, and it starts when you log in.",
            root=engine)
        return "✓ Watchdog on. The bot restarts by itself if anything goes wrong, and starts when you log in."
    if platform.startswith("win"):
        tr = f'cmd /c cd /d "{engine}" && "{base_python}" -m tradingbot.selfheal supervise --daemon'
        r = run(["schtasks", "/Create", "/F", "/TN", WIN_TASK, "/SC", "ONLOGON", "/RL", "LIMITED", "/TR", tr],
                capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError("Windows didn't accept the watchdog: " + ((r.stderr or r.stdout or "").strip()[:160]))
        run(["schtasks", "/Run", "/TN", WIN_TASK], capture_output=True, timeout=30)
        log("Watchdog turned on: if the bot crashes or freezes it is started again, and it starts when you log in.",
            root=engine)
        return "✓ Watchdog on. The bot restarts by itself if anything goes wrong, and starts when you log in."
    raise ValueError("The watchdog works on Mac and Windows.")


def watchdog_remove(engine: Path = ROOT, home: Path | None = None, platform: str = sys.platform,
                    run=subprocess.run) -> str:
    if platform == "darwin":
        p = agent_path(home)
        # bootout would also stop the supervisor; the bot it started keeps running (it's its own process).
        run(["launchctl", "bootout", f"{_gui_domain()}/{LABEL}"], capture_output=True, timeout=20)
        p.unlink(missing_ok=True)
    elif platform.startswith("win"):
        run(["schtasks", "/Delete", "/F", "/TN", WIN_TASK], capture_output=True, timeout=30)
    log("Watchdog turned off. The bot keeps running, but won't restart by itself after a crash or at login.",
        root=engine)
    return "✓ Watchdog off."


# ------------------------------------------------------------------ phone link (Tailscale)
def phone_link_check(state: dict, enabled, ts_state, serving, restart, root: Path = ROOT) -> str:
    """Called every few minutes. `state` remembers the last result so each change is logged once.
    Returns 'off', 'ok', 'fixed' or 'down'."""
    if not enabled():
        state["last"] = "off"
        return "off"
    st = ts_state()
    if not st.get("running"):
        res = "down"
        if state.get("last") != "down":
            log("Phone link is down: Tailscale isn't connected on this computer. Open the Tailscale app; "
                "the link comes back by itself.", ok=False, root=root)
    elif serving():
        res = "ok"
        if state.get("last") == "down":
            log("Phone link is back.", root=root)
    else:
        try:
            restart()
            res = "fixed"
            log("Phone link had dropped. Reconnected it.", root=root)
        except Exception as exc:  # noqa: BLE001
            res = "down"
            if state.get("last") != "down":
                log(f"Phone link dropped and couldn't be reconnected yet ({str(exc)[:120]}). Trying again in "
                    "a few minutes.", ok=False, root=root)
    state["last"] = res
    return res


# ------------------------------------------------------------------ command line
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m tradingbot.selfheal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("supervise")
    s.add_argument("--daemon", action="store_true")
    s.add_argument("--console", action="store_true")
    s.add_argument("--open", action="store_true")
    s.add_argument("--port", type=int, default=int(os.environ.get("TRADINGBOT_PORT", PORT)))
    sub.add_parser("ensure-venv")
    sub.add_parser("watchdog-on")
    sub.add_parser("watchdog-off")
    a = ap.parse_args(argv)
    if a.cmd == "supervise":
        return supervise(ROOT, a.port, daemon=a.daemon, console=a.console, open_browser=a.open)
    if a.cmd == "ensure-venv":
        return 0 if ensure_venv(ROOT) else 1
    if a.cmd == "watchdog-on":
        print(watchdog_install(ROOT))
    if a.cmd == "watchdog-off":
        print(watchdog_remove(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())

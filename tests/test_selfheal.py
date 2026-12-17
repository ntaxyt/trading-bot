"""Every self-repair path: crash, freeze, watchdog, damaged files, broken .venv, failed update,
logs and disk, stale lock, busy port, lost exchange, phone link, and the real-money safety hold."""
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tradingbot import safeio
from tradingbot import selfheal as SH
from tradingbot import settings as S
from tradingbot import updater as U
from tradingbot.broker import FakeBroker
from tradingbot.live_trader import LiveTrader, is_network_error
from tests.test_backtest import make_df


# ------------------------------------------------------------------ repair log
def test_repairs_are_logged_and_announced_once(tmp_path):
    SH.log("fixed A", root=tmp_path)
    SH.log("could not fix B", ok=False, root=tmp_path)
    first = SH.unannounced(tmp_path)
    assert [e["text"] for e in first] == ["fixed A", "could not fix B"] and first[1]["ok"] is False
    assert SH.unannounced(tmp_path) == []
    SH.log("fixed C", root=tmp_path)
    assert [e["text"] for e in SH.unannounced(tmp_path)] == ["fixed C"]
    assert SH.recent(2, tmp_path)[0]["text"] == "fixed C"


# ------------------------------------------------------------------ crash
def test_crash_is_detected_on_next_start(tmp_path):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    assert SH.mark_start(tmp_path, pid=dead.pid) is None  # first start ever
    prev = SH.mark_start(tmp_path, pid=os.getpid())  # dead.pid never marked itself clean: a crash
    assert prev and prev["pid"] == dead.pid
    SH.mark_clean(tmp_path)
    assert SH.mark_start(tmp_path, pid=dead.pid) is None  # clean stop: nothing to report


def test_after_exit_restarts_with_backoff_and_pauses_on_crash_loop():
    crashes = []
    assert SH.after_exit(42, crashes, 0)[0:2] == ("restart", 0)
    assert SH.after_exit(0, crashes, 0)[0] == "watch"
    waits = [SH.after_exit(1, crashes, t)[1] for t in range(4)]
    assert waits == [5, 10, 20, 40]
    action, wait, msg = SH.after_exit(1, crashes, 5)
    assert action == "pause" and wait == 900 and "stop losses" in msg
    assert "frozen" in SH.after_exit(SH.HANG_CODE, [], 0)[2]


def _fake_bot(tmp_path, script):
    f = tmp_path / "fakebot.py"
    f.write_text(script)
    return [sys.executable, str(f)]


def test_supervisor_restarts_after_crash(tmp_path):
    (tmp_path / "logs").mkdir()
    cmd = _fake_bot(tmp_path, f"""
import pathlib, sys
c = pathlib.Path({str(tmp_path)!r}) / "count"
n = int(c.read_text()) + 1 if c.exists() else 1
c.write_text(str(n))
if n >= 3:
    (pathlib.Path({str(tmp_path)!r}) / "logs" / "stopped_by_user").write_text("x")
    sys.exit(0)
sys.exit(3)
""")
    SH.supervise(tmp_path, port=1, daemon=True, child_cmd=cmd, alive=lambda: False, sleep=lambda s: None,
                 max_rounds=4, prestart=False)
    assert (tmp_path / "count").read_text() == "3"
    texts = [e["text"] for e in SH.events(tmp_path)]
    assert sum("stopped unexpectedly (code 3)" in t for t in texts) == 2
    assert not (tmp_path / "logs" / "supervisor.pid").exists()  # lock released


def test_supervisor_restarts_a_frozen_bot(tmp_path):
    (tmp_path / "logs").mkdir()
    cmd = _fake_bot(tmp_path, "import time; time.sleep(60)")
    t0 = time.time()
    SH.supervise(tmp_path, port=1, daemon=True, child_cmd=cmd, alive=lambda: False, sleep=lambda s: None,
                 check_every=0.2, warmup=0, hang_limit=2, max_rounds=1, prestart=False)
    assert time.time() - t0 < 20
    assert any("frozen" in e["text"] for e in SH.events(tmp_path))


def test_hang_guard_exits_when_main_loop_freezes(tmp_path):
    hb = SH.Heartbeat()
    hb.last -= 1000
    codes = []
    SH.hang_guard(hb, limit=900, root=tmp_path, exit_fn=codes.append, sleep=lambda s: None, rounds=1)
    assert codes == [SH.HANG_CODE]
    hb.beat()
    SH.hang_guard(hb, limit=900, root=tmp_path, exit_fn=codes.append, sleep=lambda s: None, rounds=1)
    assert codes == [SH.HANG_CODE]


def test_quit_is_respected(tmp_path):
    SH.request_stop(tmp_path)
    assert SH.stop_requested(tmp_path)
    SH.clear_stop(tmp_path)
    assert not SH.stop_requested(tmp_path)


# ------------------------------------------------------------------ stale lock
def test_stale_supervisor_lock_is_cleared(tmp_path):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "supervisor.pid").write_text(json.dumps({"pid": dead.pid}))
    assert SH.take_lock(tmp_path)
    assert any("lock" in e["text"] for e in SH.events(tmp_path))
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "logs" / "supervisor.pid").write_text(json.dumps({"pid": live.pid}))
        assert not SH.take_lock(tmp_path)  # a running supervisor keeps its lock
    finally:
        live.kill()


# ------------------------------------------------------------------ watchdog login item
class Runner:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __call__(self, args, **kw):
        self.calls.append(args)
        bad = any(f in args for f in self.fail)
        return SimpleNamespace(returncode=1 if bad else 0, stdout="", stderr="nope" if bad else "")


def test_watchdog_mac_install_and_remove(tmp_path):
    run = Runner()
    home, engine = tmp_path / "home", tmp_path / "Engine"
    engine.mkdir()
    msg = SH.watchdog_install(engine, home=home, platform="darwin", run=run)
    assert msg.startswith("✓")
    plist = SH.agent_path(home).read_text()
    assert "<key>KeepAlive</key><true/>" in plist and "run_background.sh" in plist and "--daemon" in plist
    assert str(engine) in plist
    assert any(c[:2] == ["launchctl", "bootstrap"] for c in run.calls)
    assert SH.watchdog_status(home, "darwin")["on"]
    SH.watchdog_remove(engine, home=home, platform="darwin", run=run)
    assert not SH.agent_path(home).exists() and not SH.watchdog_status(home, "darwin")["on"]


def test_watchdog_mac_install_reports_failure(tmp_path):
    run = Runner(fail=("bootstrap", "load"))
    with pytest.raises(RuntimeError):
        SH.watchdog_install(tmp_path, home=tmp_path / "h", platform="darwin", run=run)


def test_watchdog_windows_uses_a_logon_task(tmp_path):
    run = Runner()
    SH.watchdog_install(tmp_path, platform="win32", run=run, base_python="C:\\Python\\python.exe")
    create = next(c for c in run.calls if "/Create" in c)
    assert "ONLOGON" in create and any("supervise --daemon" in a for a in create)
    assert SH.watchdog_status(platform="win32", run=run)["on"]
    SH.watchdog_remove(tmp_path, platform="win32", run=run)
    assert any("/Delete" in c for c in run.calls)


# ------------------------------------------------------------------ damaged files
def test_damaged_file_and_backup_restore_from_snapshot(tmp_path):
    f = tmp_path / "state.json"
    safeio.write_json(f, {"v": 1})
    safeio.write_json(f, {"v": 2})  # makes .bak and today's snapshot of v1
    assert list((tmp_path / ".snapshots").glob("state.json.*"))
    f.write_text("{broken")
    (tmp_path / "state.json.bak").write_text("also broken")
    safeio.repairs(clear=True)
    assert safeio.read_json(f, None) == {"v": 1}
    assert "saved copy" in safeio.repairs(clear=True)[0]
    assert json.loads(f.read_text()) == {"v": 1}  # written back
    assert (tmp_path / "state.json.damaged").exists()


def test_damaged_settings_are_reported(tmp_path):
    sp = tmp_path / "settings.toml"
    S.save(S.defaults(), sp)
    sp.write_text('coins = ["BTC"]\nthis is = = broken\n')
    safeio.repairs(clear=True)
    s = S.load(sp)
    assert s["coins"] == ["BTC"] and s["live_enabled"] is False
    assert any("settings.toml was damaged" in n for n in safeio.repairs(clear=True))


# ------------------------------------------------------------------ broken .venv
class VenvRunner:
    """Pretends to be python/pip. `state` says what works."""
    def __init__(self, root, imports_ok=False, python_runs=True, pip_ok=True, fixed_by_pip=True):
        self.root, self.calls = root, []
        self.imports_ok, self.python_runs, self.pip_ok, self.fixed_by_pip = imports_ok, python_runs, pip_ok, fixed_by_pip

    def __call__(self, args, **kw):
        self.calls.append(args)
        ok = lambda c=0, err="": SimpleNamespace(returncode=c, stdout="", stderr=err)  # noqa: E731
        if args[1:3] == ["-m", "venv"]:
            py = SH.venv_python(self.root)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
            self.python_runs, self.imports_ok = True, False
            return ok()
        if args[1:] == ["-c", "pass"]:
            return ok(0 if self.python_runs else 1)
        if args[1:3] == ["-m", "pip"]:
            if "-r" in args and self.pip_ok and self.python_runs and self.fixed_by_pip:
                self.imports_ok = True
            return ok(0 if self.pip_ok else 1)
        if args[1] == "-c":
            return ok(0) if (self.imports_ok and self.python_runs) else ok(1, "ModuleNotFoundError: No module named 'pandas'")
        return ok()


def _venv_root(tmp_path, stamp=True):
    (tmp_path / "requirements.txt").write_text("numpy>=1\npandas>=2\nscikit-learn>=1.4\npytest>=8\n")
    py = SH.venv_python(tmp_path)
    py.parent.mkdir(parents=True)
    py.write_text("")
    if stamp:
        time.sleep(0.01)
        (tmp_path / ".venv" / ".installed").touch()
    return tmp_path


def test_import_names_from_requirements(tmp_path):
    _venv_root(tmp_path)
    assert SH.import_names(tmp_path) == ["numpy", "pandas", "sklearn"]


def test_healthy_venv_is_left_alone(tmp_path):
    root = _venv_root(tmp_path)
    run = VenvRunner(root, imports_ok=True)
    assert SH.ensure_venv(root, "python3", run)
    assert not any("pip" in c for c in run.calls) and not SH.events(root)


def test_missing_packages_are_reinstalled(tmp_path):
    root = _venv_root(tmp_path)
    run = VenvRunner(root)
    assert SH.ensure_venv(root, "python3", run)
    assert any(c[1:3] == ["-m", "pip"] and "-r" in c for c in run.calls)
    assert not any(c[1:3] == ["-m", "venv"] for c in run.calls)
    assert "Reinstalled" in SH.events(root)[-1]["text"]


def test_broken_venv_is_rebuilt(tmp_path):
    root = _venv_root(tmp_path)
    run = VenvRunner(root, python_runs=False)
    assert SH.ensure_venv(root, "python3", run)
    assert any(c[1:3] == ["-m", "venv"] for c in run.calls)
    ev = SH.events(root)[-1]
    assert ev["ok"] and "Rebuilt" in ev["text"]
    assert (root / ".venv" / ".installed").exists()


def test_failed_rebuild_is_reported(tmp_path):
    root = _venv_root(tmp_path)
    run = VenvRunner(root, python_runs=False, pip_ok=False)
    assert not SH.ensure_venv(root, "python3", run)
    assert SH.events(root)[-1]["ok"] is False


# ------------------------------------------------------------------ failed update
def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr("ntaxyt-trading-bot-abc/" + name, data)
    return buf.getvalue()


def _installed(tmp_path):
    (tmp_path / "tradingbot").mkdir()
    (tmp_path / "tradingbot" / "__init__.py").write_text('__version__ = "1.0.0"\n')
    (tmp_path / "tradingbot" / "app.py").write_text("old app")
    (tmp_path / "settings.toml").write_text("mine")
    U.install(_zip({"tradingbot/__init__.py": '__version__ = "9.9.9"\n', "tradingbot/app.py": "broken app",
                    "tradingbot/newthing.py": "new", "settings.toml": "theirs"}), tmp_path)
    return tmp_path


def test_failed_update_rolls_back_after_two_tries(tmp_path):
    root = _installed(tmp_path)
    d = SH.pending_update(root)
    assert d["to"] == "9.9.9" and d["added"] == ["tradingbot/newthing.py"]
    SH.note_start(root)
    assert not SH.check_rollback(root)  # first try: give it a chance
    SH.note_start(root)
    assert SH.check_rollback(root)      # second try failed too: go back
    assert (root / "tradingbot" / "app.py").read_text() == "old app"
    assert not (root / "tradingbot" / "newthing.py").exists()
    assert (root / "settings.toml").read_text() == "mine"
    assert SH.pending_update(root) is None
    assert json.loads((root / "update.json").read_text())["bad_version"] == "9.9.9"
    assert "went back to version" in SH.events(root)[-1]["text"]


def test_healthy_update_is_kept(tmp_path):
    root = _installed(tmp_path)
    SH.note_start(root)
    assert SH.confirm_update(root)["to"] == "9.9.9"
    SH.note_start(root)
    SH.note_start(root)
    assert not SH.check_rollback(root)
    assert (root / "tradingbot" / "app.py").read_text() == "broken app"


def test_rolled_back_version_is_not_offered_again(tmp_path, monkeypatch):
    monkeypatch.setattr(U, "load", lambda: {"bad_version": "9.9.9"})
    monkeypatch.setitem(U._state, "latest", "9.9.9")
    assert U.status()["available"] is False and U.status()["rolled_back"] == "9.9.9"
    monkeypatch.setitem(U._state, "latest", "9.9.10")
    assert U.status()["available"] is True


# ------------------------------------------------------------------ logs and disk
def test_big_logs_are_rotated_in_place(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    f = logs / "bot.log"
    f.write_bytes(b"x" * 3000)
    with open(f, "ab") as writer:  # a running bot keeps its file open
        assert SH.rotate_logs(tmp_path, max_bytes=1000) == ["bot.log"]
        writer.write(b"after")
    assert f.read_bytes().endswith(b"after") and f.stat().st_size < 100
    assert (logs / "bot.log.1").stat().st_size == 500
    for _ in range(5):
        f.write_bytes(b"y" * 3000)
        SH.rotate_logs(tmp_path, max_bytes=1000, keep=3)
    assert sorted(p.name for p in logs.glob("bot.log.*")) == ["bot.log.1", "bot.log.2", "bot.log.3"]


def test_low_disk_frees_old_leftovers(tmp_path):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "bot.log.2").write_bytes(b"z" * 5000)
    for name in ("a", "b", "c", "d"):
        (tmp_path / ".backup" / name).mkdir(parents=True)
        (tmp_path / ".backup" / name / "f").write_bytes(b"b" * 100)
    full = lambda p: SimpleNamespace(free=10)  # noqa: E731
    assert SH.free_space(tmp_path, usage=full) >= 5200
    assert sorted(p.name for p in (tmp_path / ".backup").iterdir()) == ["c", "d"]  # newest 2 kept for rollback
    assert SH.free_space(tmp_path, usage=lambda p: SimpleNamespace(free=10 ** 12)) == 0


# ------------------------------------------------------------------ phone link
def test_phone_link_reconnects_and_reports_once(tmp_path):
    st, fixed = {}, []
    args = dict(enabled=lambda: True, root=tmp_path)
    assert SH.phone_link_check(st, ts_state=lambda: {"running": True}, serving=lambda: True,
                               restart=lambda: None, **args) == "ok"
    assert SH.phone_link_check(st, ts_state=lambda: {"running": True}, serving=lambda: False,
                               restart=lambda: fixed.append(1), **args) == "fixed"
    assert fixed == [1]
    for _ in range(3):
        assert SH.phone_link_check(st, ts_state=lambda: {"running": False}, serving=lambda: False,
                                   restart=lambda: None, **args) == "down"
    assert SH.phone_link_check(st, ts_state=lambda: {"running": True}, serving=lambda: True,
                               restart=lambda: None, **args) == "ok"
    texts = [e["text"] for e in SH.events(tmp_path)]
    assert sum("Phone link is down" in t for t in texts) == 1 and texts[-1] == "Phone link is back."
    assert SH.phone_link_check(st, enabled=lambda: False, ts_state=None, serving=None, restart=None) == "off"


# ------------------------------------------------------------------ busy port / frozen old copy
def test_hello_ignores_other_programs():
    assert SH.hello(1, timeout=0.5) is None


# ------------------------------------------------------------------ exchange / internet + real-money safety
@pytest.fixture
def live(tmp_path):
    sp = tmp_path / "settings.toml"
    s = S.defaults()
    s.update(coins=["BTC"], max_money=1000.0, mode="balanced")
    S.save(s, sp)
    S.set_value("live_enabled", "true", sp, confirmed=True)
    df = make_df(2000, seed=3)
    broker = FakeBroker({"BTC": float(df.close.iloc[-1])}, cash=1000.0, market="futures")
    box = {"fail": None}

    def factory(s, m):
        if box["fail"]:
            raise box["fail"]
        return broker
    msgs = []
    lt = LiveTrader(broker_factory=factory, data_fn=lambda c, s: df, signal_fn=lambda d, p: 1.0,
                    notify=msgs.append, state_dir=tmp_path / "live", settings_path=sp, hold=True)
    return lt, broker, sp, msgs, box


class NetworkError(Exception):
    pass


class AuthenticationError(Exception):
    pass


def test_network_errors_are_recognised():
    assert is_network_error(NetworkError("x"))
    assert is_network_error(OSError("Connection reset by peer"))
    assert not is_network_error(AuthenticationError("invalid api key"))
    assert not is_network_error(ValueError("bad symbol"))


def test_lost_connection_backs_off_and_resumes(live):
    lt, broker, sp, msgs, box = live
    box["fail"] = NetworkError("Connection timed out")
    lt.monitor()
    assert S.load(sp)["live_enabled"] is True  # NOT switched off
    assert lt.net_fails == 1 and lt.retry_at > time.time()
    lt.monitor()  # still waiting: doesn't even try
    assert lt.net_fails == 1
    box["fail"] = None
    lt.retry_at = 0
    lt.monitor()
    assert lt.broker is broker and lt.net_fails == 0
    assert any("connection is back" in m for m in msgs)


def test_key_problem_still_switches_off(live):
    lt, broker, sp, msgs, box = live
    box["fail"] = AuthenticationError("invalid api key")
    lt.monitor()
    assert S.load(sp)["live_enabled"] is False


def test_hold_blocks_new_real_trades_until_released(live):
    lt, broker, sp, msgs, box = live
    lt.monitor()
    lt.on_candle()
    assert broker.position("BTC") == 0  # held: no new trade
    assert lt.stops_checked
    lt.release_hold()
    lt.on_candle()
    assert broker.position("BTC") > 0
    assert any("Health check passed" in m for m in msgs)


def test_restart_reconfirms_open_stops(live, tmp_path):
    lt, broker, sp, msgs, box = live
    lt.hold = False
    lt.monitor()
    lt.on_candle()
    stop = lt.st["coins"]["BTC"]["stop"]
    assert broker.position("BTC") > 0 and stop > 0
    # crash + restart: a new LiveTrader with the saved state, holding
    placed = []
    orig = broker.place_stop
    broker.place_stop = lambda c, q, p: (placed.append((c, q, p)), orig(c, q, p))[1]
    lt2 = LiveTrader(broker_factory=lambda s, m: broker, data_fn=lt.data_fn, signal_fn=lt.signal_fn,
                     notify=msgs.append, state_dir=tmp_path / "live", settings_path=sp, hold=True)
    lt2.monitor()
    assert placed == [("BTC", broker.position("BTC"), stop)]
    assert lt2.stops_checked and lt2.hold


def test_restart_sets_safety_stop_or_closes_past_stop(live):
    lt, broker, sp, msgs, box = live
    broker.order("BTC", 0.001)  # a position the bot has no record of
    lt.monitor()
    st = lt.st["coins"]["BTC"]["stop"]
    assert st == pytest.approx(broker.price("BTC") * 0.95)
    assert any("safety stop" in m for m in msgs)
    # price fell through the stop while the bot was down: it closes the trade
    lt.stops_checked = False
    broker.move_price("BTC", st * 0.99)
    lt.monitor()
    assert broker.position("BTC") == 0


def test_app_safety_gate_needs_every_check(monkeypatch):
    from tradingbot import app as A
    s = S.defaults()
    monkeypatch.setattr(A.S, "load", lambda *a: s)
    monkeypatch.setattr(A.SH, "disk_free", lambda root: 10 ** 12)
    fake = SimpleNamespace(live=SimpleNamespace(broker=None, stops_checked=False), data={"state": "loading"})
    gate = lambda: A.App.safety_gate(fake)  # noqa: E731
    assert gate() == (False, "Real-money trading is off.")
    s["live_enabled"] = True
    assert "exchange" in gate()[1]
    fake.live.broker = object()
    assert "stop losses" in gate()[1]
    fake.live.stops_checked = True
    assert "prices" in gate()[1]
    fake.data = {"state": "ok"}
    monkeypatch.setattr(A.SH, "disk_free", lambda root: 10)
    assert "disk" in gate()[1]
    monkeypatch.setattr(A.SH, "disk_free", lambda root: 10 ** 12)
    assert gate() == (True, "All checks passed.")


def test_watchdog_mac_folder_not_writable_explains_fix(tmp_path, monkeypatch):
    def deny(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(SH.Path, "write_text", deny)
    with pytest.raises(RuntimeError, match="sudo chown"):
        SH.watchdog_install(tmp_path, home=tmp_path / "h", platform="darwin", run=Runner())

import calendar

from tradingbot import updater as U


def _setup(tmp_path, monkeypatch, latest="99.0.0"):
    monkeypatch.setattr(U, "FILE", tmp_path / "update.json")
    monkeypatch.setattr(U, "ROOT", tmp_path)
    monkeypatch.setitem(U._state, "latest", latest)
    monkeypatch.setitem(U._state, "busy", False)
    calls = []
    monkeypatch.setattr(U, "update_now", lambda: calls.append(1) or latest)
    return calls


QUIET = calendar.timegm((2026, 12, 15, 2, 30, 0))     # 02:30 UTC, mid-candle
CLOSE = calendar.timegm((2026, 12, 15, 4, 3, 0))      # 04:03 UTC, just after a candle closed


def test_on_by_default_and_installs(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    assert U.auto_on() and U.status()["auto"]
    assert U.auto_tick(QUIET) == "99.0.0" and calls == [1]


def test_switch_off_means_no_install(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    U.set_auto(False)
    assert not U.status()["auto"]
    assert U.auto_tick(QUIET) is None and calls == []


def test_waits_out_candle_close(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    assert U.auto_tick(CLOSE) is None and calls == []


def test_no_install_when_nothing_new_or_bad_version(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch, latest=U.__version__)
    assert U.auto_tick(QUIET) is None
    calls = _setup(tmp_path, monkeypatch, latest="99.0.0")
    U.save({"bad_version": "99.0.0"})
    assert U.auto_tick(QUIET) is None and calls == []


def test_waits_while_last_update_unconfirmed(tmp_path, monkeypatch):
    calls = _setup(tmp_path, monkeypatch)
    (tmp_path / "update_pending.json").write_text("{}")
    assert U.auto_tick(QUIET) is None and calls == []

import threading

import pytest

from tradingbot import scanner, settings as S


def _scanner():
    s = scanner.Scanner.__new__(scanner.Scanner)
    s.lock, s.state, s.progress, s.updated = threading.Lock(), "done", "", "x"
    s.coins = {
        "SOL": {"symbol": "SOL", "name": "Solana", "volume_usd": 8e7, "on_bybit": True, "score": 0.8,
                "price": 100.0, "change24": 0.02, "market_cap": 5e10, "risk": "HIGH"},
        "DOGE": {"symbol": "DOGE", "name": "Dogecoin", "volume_usd": 9e7, "on_bybit": True, "score": -0.6,
                 "price": 0.1, "change24": 0.09, "market_cap": 2e10, "risk": "MEDIUM"},
        "BTC": {"symbol": "BTC", "name": "Bitcoin", "volume_usd": 5e9, "on_bybit": True, "score": 0.2,
                "price": 90000.0, "change24": -0.01, "market_cap": 2e12, "risk": "LOW"},
        "XYZ": {"symbol": "XYZ", "name": "Xyz", "volume_usd": 1e5, "on_bybit": False, "score": None,
                "price": 1.0, "change24": 0.5, "market_cap": 0, "risk": None}}
    return s


def names(r):
    return [c["symbol"] for c in r["coins"]]


def test_default_coins_are_the_top_20():
    assert len(S.TOP_COINS) == 20 and S.defaults()["coins"] == S.TOP_COINS
    assert len(set(S.TOP_COINS)) == 20


def test_sort_every_column_both_directions_and_missing_last():
    s = _scanner()
    assert names(s.search(sort="cap"))[:3] == ["BTC", "SOL", "DOGE"]
    assert names(s.search(sort="cap", desc=False))[-1] == "XYZ"
    assert names(s.search(sort="change"))[0] == "XYZ"
    assert names(s.search(sort="price", desc=False))[0] == "DOGE"
    assert names(s.search(sort="name"))[:2] == ["BTC", "DOGE"]            # A to Z by default
    assert names(s.search(sort="name", desc=True))[0] == "XYZ"
    assert names(s.search(sort="risk"))[0] == "BTC"                         # safest first by default
    assert names(s.search(sort="risk"))[-1] == "XYZ"                        # unknown risk goes last
    assert names(s.search(sort="score"))[-1] == "XYZ"                       # not scored goes last, either way
    assert names(s.search(sort="score", desc=False))[-1] == "XYZ"


def test_exact_symbol_list_keeps_unknown_coins():
    s = _scanner()
    r = s.search(symbols=["btc", "NEWCOIN", "SOL"], view="all", sort="volume")
    assert names(r) == ["BTC", "SOL", "NEWCOIN"]                            # NEWCOIN has no volume/price: last
    assert r["coins"][2]["price"] is None


def test_set_value_dedupes_and_limits_coins(tmp_path):
    p = tmp_path / "s.toml"
    S.set_value("coins", "btc ETH BTCUSDT", p)
    assert S.load(p)["coins"] == ["BTC", "ETH"]
    with pytest.raises(ValueError):
        S.set_value("coins", [f"C{i}" for i in range(S.MAX_COINS + 1)], p)


def _app(monkeypatch, tmp_path, coins):
    from tradingbot import app as A
    p = tmp_path / "s.toml"
    monkeypatch.setattr(S, "SETTINGS_FILE", p)
    monkeypatch.setattr(S.set_value, "__defaults__", (p, False))
    monkeypatch.setattr(S.load, "__defaults__", (p,))
    S.save({**S.defaults(), "coins": coins}, p)
    a = A.App.__new__(A.App)
    a.scanner = _scanner()
    a.offline = True
    a.notify = lambda m: None
    a.tick = lambda force=False: None
    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(1))
    return a, p, started


def test_change_coins_adds_removes_and_restarts_paper(monkeypatch, tmp_path):
    a, p, started = _app(monkeypatch, tmp_path, ["BTC", "ETH"])
    msg = a.change_coins({"add": ["sol", "ETH"], "remove": ["BTC"]})
    assert S.load(p)["coins"] == ["ETH", "SOL"]
    assert "added SOL" in msg and "removed BTC" in msg and "2 coins" in msg and started


def test_change_coins_guards(monkeypatch, tmp_path):
    a, p, _ = _app(monkeypatch, tmp_path, ["BTC", "ETH"])
    with pytest.raises(ValueError, match="at least one"):
        a.change_coins({"remove": ["BTC", "ETH"]})
    with pytest.raises(ValueError, match="isn't on Bybit"):
        a.change_coins({"add": ["XYZ"]})
    assert "Nothing to change" in a.change_coins({"add": ["BTC"]})
    a.change_coins({"top20": True})
    assert S.load(p)["coins"] == S.TOP_COINS

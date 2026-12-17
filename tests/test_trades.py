import numpy as np
import pandas as pd

from tradingbot import trades as TR
from tradingbot.engine import PROFILES, simulate


def _df(n=1200):
    idx = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
    t = np.arange(n)
    p = 100 * np.exp(np.cumsum(0.002 * np.sign(np.sin(t / 60))) + 0.003 * np.sin(t / 7))
    return pd.DataFrame({"open": p, "high": p * 1.005, "low": p * 0.995, "close": p, "volume": 1.0}, index=idx)


def test_paper_trades_add_up_to_the_balance():
    df = _df()
    sig = pd.Series(np.sign(np.sin(np.arange(len(df)) / 15)), index=df.index)
    res = simulate(df, sig, PROFILES["balanced"], use_controls=False)
    start = df.index[300]
    eq = res.equity[res.equity.index >= start]
    eq = eq / eq.iloc[0] * 500
    book = TR.from_sim("BTC", df, res, eq, start)
    assert len(book) >= 3
    assert sum(t["open"] for t in book) <= 1
    # profit of all trades (+ open one) = change in the coin's money (flat periods earn nothing)
    assert abs(sum(t["pnl"] for t in book) - (eq.iloc[-1] - 500)) < 1.0
    t = book[0]
    assert t["side"] in ("long", "short") and t["entry"] > 0 and len(t["chart"]["p"]) <= 92
    b = TR.bundle(book)
    assert b["stats"]["closed"] == len(b["closed"]) and 0 <= b["stats"]["win_rate"] <= 1


def test_real_trades_from_orders(tmp_path):
    f = tmp_path / "orders.csv"
    f.write_text("time_utc,coin,qty,price,reason\n"
                 "2026-12-01T00:00:00+00:00,BTC,0.01,90000,enter\n"
                 "2026-12-02T00:00:00+00:00,BTC,-0.01,93000,exit\n"
                 "2026-12-03T00:00:00+00:00,ETH,0.5,3000,enter\n"
                 "2026-12-04T00:00:00+00:00,SOL,1,200,enter\n")
    pos = [{"coin": "ETH", "qty": 0.5, "price": 3100, "entry": 3000, "stop": 2850}]
    book = TR.from_orders(f, {}, pos)
    by = {t["coin"]: t for t in book}
    assert by["BTC"]["pnl"] == 30.0 and not by["BTC"]["open"]
    assert by["ETH"]["open"] and by["ETH"]["pnl"] == 50.0 and by["ETH"]["stop"] == 2850
    assert not by["SOL"]["open"] and "Stop loss" in by["SOL"]["exit_reason"]

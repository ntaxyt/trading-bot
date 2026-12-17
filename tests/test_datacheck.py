import numpy as np
import pandas as pd
import pytest

from tradingbot import datacheck as dc

BAR = pd.Timedelta(hours=4)


def frame(n=50, start="2026-01-01", base=100.0):
    idx = pd.date_range(start, periods=n, freq=BAR, tz="UTC")
    c = base + np.arange(n) * 0.1
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 10.0}, index=idx)


def test_sanity_removes_broken_candles():
    df = frame()
    df.iloc[5, df.columns.get_loc("high")] = 1.0        # high below low
    df.iloc[7, df.columns.get_loc("close")] = np.nan
    df.iloc[9, df.columns.get_loc("low")] = -3.0
    out, removed = dc.sanity(df)
    assert removed == 3 and len(out) == 47


def test_sanity_removes_one_candle_glitch_but_keeps_real_crash():
    df = frame()
    df.iloc[20, df.columns.get_loc("close")] = 10.0    # bad tick that instantly reverses
    df.iloc[20, df.columns.get_loc("low")] = 9.0
    out, removed = dc.sanity(df)
    assert removed == 1 and df.index[20] not in out.index
    crash = frame()
    crash.loc[crash.index[25:], ["open", "high", "low", "close"]] *= 0.5   # permanent -50%
    out, removed = dc.sanity(crash)
    assert removed == 0


def test_gaps_and_freshness():
    df = frame().drop(frame().index[10])
    assert dc.find_gaps(df, BAR) == [frame().index[10]]
    now = df.index[-1] + BAR * 2           # last candle just closed one bar ago
    assert dc.bars_behind(df, BAR, now) == 1
    dc.check_fresh(df, BAR, "BTC", now=now)
    with pytest.raises(dc.DataError):
        dc.check_fresh(df, BAR, "BTC", now=df.index[-1] + BAR * 10)


def test_cross_check():
    a, b = frame(), frame()
    assert dc.cross_check(a, b, "A", "B") is None
    b2 = b.copy()
    b2["close"] *= 1.01
    assert "differ" in dc.cross_check(a, b2, "A", "B")
    b3 = b.copy()
    b3.iloc[-1, b3.columns.get_loc("close")] *= 1.2
    with pytest.raises(dc.DataError):
        dc.cross_check(a, b3, "A", "B")

"""Candidate strategies.

Every strategy is a function  f(df, **params) -> pd.Series  of target
positions in [0, 1], one value per bar, using ONLY data up to that bar's
close. Lookback lengths are given in DAYS so the same settings work on
any candle size (4h, 1d, ...).
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Callable

import numpy as np
import pandas as pd

from ..backtest import bar_seconds


def bars_per_day(df: pd.DataFrame) -> float:
    step = bar_seconds(df.index)
    return 86400 / step


def _n(df, days) -> int:
    return max(1, int(round(days * bars_per_day(df))))


def _hold_state(entry: np.ndarray, exit_: np.ndarray) -> np.ndarray:
    """Turn entry/exit booleans into a 0/1 position that stays on until exit."""
    pos = np.zeros(len(entry))
    state = 0.0
    for i in range(len(entry)):
        if state == 0.0 and entry[i]:
            state = 1.0
        elif state == 1.0 and exit_[i]:
            state = 0.0
        pos[i] = state
    return pos


# ---------------------------------------------------------------- strategies

def buy_hold(df):
    return pd.Series(1.0, index=df.index)


def sma_cross(df, fast, slow):
    """Trend: in the market while the fast average is above the slow one."""
    if fast >= slow:
        return None
    c = df["close"]
    f = c.rolling(_n(df, fast)).mean()
    s = c.rolling(_n(df, slow)).mean()
    return (f > s).astype(float)


def donchian(df, entry, exit):
    """Trend/breakout: buy a new N-day high, sell a new M-day low."""
    if exit >= entry:
        return None
    c = df["close"]
    hi = df["high"].rolling(_n(df, entry)).max().shift(1)  # previous bars only
    lo = df["low"].rolling(_n(df, exit)).min().shift(1)
    pos = _hold_state((c > hi).values, (c < lo).values)
    return pd.Series(pos, index=df.index)


def tsmom(df, lookback):
    """Time-series momentum: hold if price is higher than `lookback` days ago."""
    c = df["close"]
    return (c / c.shift(_n(df, lookback)) - 1 > 0).astype(float)


def trend_voltarget(df, lookback, target_vol):
    """Momentum filter + position sized so expected yearly volatility ~= target."""
    c = df["close"]
    bpd = bars_per_day(df)
    on = (c / c.shift(_n(df, lookback)) - 1 > 0).astype(float)
    r = c.pct_change()
    realized = r.rolling(_n(df, 30)).std() * np.sqrt(365.25 * bpd)
    size = (target_vol / realized).clip(upper=1.0)
    # Only resize in 25% steps to avoid paying fees on tiny rebalances.
    size = (size * 4).round() / 4
    return (on * size).fillna(0.0)


def rsi(series: pd.Series, n: int) -> pd.Series:
    d = series.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


def rsi_reversion(df, period, buy_below, sell_above):
    """Mean reversion: buy when oversold (RSI low), sell when it recovers."""
    r = rsi(df["close"], _n(df, period))
    pos = _hold_state((r < buy_below).values, (r > sell_above).values)
    return pd.Series(pos, index=df.index)


def bollinger_reversion(df, window, k):
    """Mean reversion: buy below the lower Bollinger band, sell at the middle."""
    c = df["close"]
    n = _n(df, window)
    mid = c.rolling(n).mean()
    sd = c.rolling(n).std()
    pos = _hold_state((c < mid - k * sd).values, (c > mid).values)
    return pd.Series(pos, index=df.index)


# ---------------------------------------------------------------- registry

@dataclass
class Strategy:
    name: str
    kind: str
    func: Callable
    grid: dict

    def param_sets(self):
        keys = list(self.grid)
        for values in product(*(self.grid[k] for k in keys)):
            yield dict(zip(keys, values))

    def signal(self, df, params):
        return self.func(df, **params)


STRATEGIES = [
    Strategy("buy_hold", "benchmark", buy_hold, {}),
    Strategy("sma_cross", "trend", sma_cross,
             {"fast": [5, 10, 20, 50], "slow": [30, 50, 100, 200]}),
    Strategy("donchian", "trend", donchian,
             {"entry": [20, 40, 60, 100], "exit": [10, 20, 40]}),
    Strategy("tsmom", "trend", tsmom, {"lookback": [7, 14, 30, 60, 90, 180]}),
    Strategy("trend_voltarget", "trend", trend_voltarget,
             {"lookback": [14, 30, 60, 90], "target_vol": [0.3, 0.5, 0.8]}),
    Strategy("rsi_reversion", "mean_reversion", rsi_reversion,
             {"period": [2, 3, 5, 14], "buy_below": [20, 30], "sell_above": [50, 70]}),
    Strategy("bollinger_reversion", "mean_reversion", bollinger_reversion,
             {"window": [10, 20, 40], "k": [1.5, 2.0, 2.5]}),
]
STRATEGY_BY_NAME = {s.name: s for s in STRATEGIES}

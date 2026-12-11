"""Candidate strategies.

Each strategy is a function  f(df, **params) -> pd.Series  giving, for every
bar, the position the bot wants: +1 = fully long (bet on price rising),
-1 = fully short (bet on falling), 0 = no position, values in between =
partial. It may only use data up to that bar's close. In "safe" (spot) mode
shorts are ignored and treated as 0.

How big "fully" is in money is decided by the risk profile, not here.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Callable

import numpy as np
import pandas as pd

from ..indicators import (channel_position, efficiency_ratio, momentum, n_bars,
                          rsi, sma, volume_z)


def _state(long_in, long_out, short_in, short_out) -> np.ndarray:
    """Turn entry/exit conditions into a position that holds until exit."""
    n = len(long_in)
    pos = np.zeros(n)
    s = 0.0
    for i in range(n):
        if s == 0.0:
            if long_in[i]:
                s = 1.0
            elif short_in[i]:
                s = -1.0
        elif s > 0:
            if short_in[i]:
                s = -1.0
            elif long_out[i]:
                s = 0.0
        else:
            if long_in[i]:
                s = 1.0
            elif short_out[i]:
                s = 0.0
        pos[i] = s
    return pos


def _series(df, arr):
    return pd.Series(arr, index=df.index, dtype=float)


# ----------------------------------------------------------- trend following

def sma_cross(df, fast, slow):
    """Trend: long while the fast average is above the slow one, else short."""
    if fast >= slow:
        return None
    f, s = sma(df, fast), sma(df, slow)
    return _series(df, np.where(f > s, 1.0, -1.0)).where(s.notna(), 0.0)


def tsmom(df, lookback):
    """Momentum: long if price is higher than `lookback` days ago, else short."""
    m = momentum(df, lookback)
    return np.sign(m).fillna(0.0)


def mtf_trend(df, base, agree_all):
    """Multi-timeframe trend: momentum over base/4, base and 3*base days must
    point the same way (agree_all) or the majority decides with partial size."""
    votes = sum(np.sign(momentum(df, d)).fillna(0.0) for d in (base / 4, base, base * 3))
    if agree_all:
        return _series(df, np.where(votes == 3, 1.0, np.where(votes == -3, -1.0, 0.0)))
    return votes / 3.0


def donchian(df, entry, exit):
    """Breakout: buy a new `entry`-day high, short a new low. Exit on the
    opposite `exit`-day extreme."""
    if exit >= entry:
        return None
    c = df["close"]
    hi = df["high"].rolling(n_bars(df, entry)).max().shift(1)
    lo = df["low"].rolling(n_bars(df, entry)).min().shift(1)
    xhi = df["high"].rolling(n_bars(df, exit)).max().shift(1)
    xlo = df["low"].rolling(n_bars(df, exit)).min().shift(1)
    return _series(df, _state((c > hi).values, (c < xlo).values,
                              (c < lo).values, (c > xhi).values))


def breakout_volume(df, entry, vol_z):
    """Breakout confirmed by unusually heavy volume (a sign of real buying or
    selling pressure). Exits when price returns to the middle of the range."""
    c = df["close"]
    n = n_bars(df, entry)
    hi = df["high"].rolling(n).max().shift(1)
    lo = df["low"].rolling(n).min().shift(1)
    mid = (hi + lo) / 2
    vz = volume_z(df, 30)
    return _series(df, _state(((c > hi) & (vz > vol_z)).values, (c < mid).values,
                              ((c < lo) & (vz > vol_z)).values, (c > mid).values))


# ----------------------------------------------------------- mean reversion

def rsi_reversion(df, period, band):
    """Buy when RSI says oversold (< band), short when overbought (> 100-band);
    exit when RSI gets back to 50."""
    r = rsi(df["close"], n_bars(df, period))
    return _series(df, _state((r < band).values, (r > 50).values,
                              (r > 100 - band).values, (r < 50).values))


def bollinger_reversion(df, window, k):
    """Buy below the lower Bollinger band, short above the upper band, exit at
    the middle line."""
    c = df["close"]
    n = n_bars(df, window)
    mid = c.rolling(n).mean()
    sd = c.rolling(n).std()
    return _series(df, _state((c < mid - k * sd).values, (c > mid).values,
                              (c > mid + k * sd).values, (c < mid).values))


# ----------------------------------------------------------- regime switching

def regime_switch(df, window, threshold):
    """Reads the market's character first: in a clean trend (high efficiency
    ratio) follow momentum; in choppy markets fade extremes (Bollinger)."""
    er = efficiency_ratio(df, window)
    trend = np.sign(momentum(df, window)).fillna(0.0)
    revert = bollinger_reversion(df, window, 2.0)
    out = np.where(er > threshold, trend, revert)
    return _series(df, out).where(er.notna(), 0.0)


def buy_hold(df):
    return pd.Series(1.0, index=df.index)


# ----------------------------------------------------------- registry

@dataclass
class Strategy:
    name: str
    kind: str
    func: Callable
    grid: dict
    description: str = ""

    def param_sets(self):
        keys = list(self.grid)
        for values in product(*(self.grid[k] for k in keys)):
            yield dict(zip(keys, values))

    def signal(self, df, params):
        return self.func(df, **params)


STRATEGIES = [
    Strategy("sma_cross", "trend", sma_cross,
             {"fast": [5, 10, 20, 50], "slow": [30, 50, 100, 200]},
             "Moving-average crossover"),
    Strategy("tsmom", "trend", tsmom, {"lookback": [7, 14, 30, 60, 90, 180]},
             "Momentum (is price higher than N days ago?)"),
    Strategy("mtf_trend", "trend", mtf_trend,
             {"base": [10, 20, 40, 60], "agree_all": [True, False]},
             "Multi-timeframe trend (3 horizons must agree)"),
    Strategy("donchian", "breakout", donchian,
             {"entry": [20, 40, 60, 100], "exit": [10, 20, 40]},
             "Channel breakout (new highs / new lows)"),
    Strategy("breakout_volume", "breakout", breakout_volume,
             {"entry": [10, 20, 40], "vol_z": [0.5, 1.0, 1.5]},
             "Breakout confirmed by heavy volume"),
    Strategy("rsi_reversion", "mean_reversion", rsi_reversion,
             {"period": [2, 3, 5, 14], "band": [15, 20, 30]},
             "RSI oversold/overbought reversal"),
    Strategy("bollinger_reversion", "mean_reversion", bollinger_reversion,
             {"window": [5, 10, 20, 40], "k": [1.5, 2.0, 2.5]},
             "Bollinger band reversal"),
    Strategy("regime_switch", "adaptive", regime_switch,
             {"window": [10, 20, 30], "threshold": [0.2, 0.3, 0.4]},
             "Regime switch: trend-follow in trends, fade in chop"),
]
STRATEGY_BY_NAME = {s.name: s for s in STRATEGIES}


# ----------------------------------------------------------- short-term (basket)

def pump_rider(df, burst_days, z, hold_days):
    """Catch a short burst: a fast move bigger than `z` normal moves AND heavy
    volume. Ride it with a trailing exit (give back ~1.5 days of normal
    movement from the best price) or leave after `hold_days`, whichever first.
    Works both ways: sharp dumps are shorted."""
    from ..indicators import daily_volatility
    c = df["close"].values
    nb = n_bars(df, burst_days)
    vol = daily_volatility(df, 30)
    ret = (df["close"] / df["close"].shift(nb) - 1).values
    thr = (z * vol * np.sqrt(burst_days)).values
    vz = volume_z(df, 30).values
    trail = (1.5 * vol).values
    max_hold = n_bars(df, hold_days)
    pos = np.zeros(len(c))
    s, held, best = 0.0, 0, 0.0
    for i in range(len(c)):
        if s != 0.0:
            held += 1
            best = max(best, c[i]) if s > 0 else min(best, c[i])
            gave_back = (c[i] < best * (1 - trail[i])) if s > 0 else (c[i] > best * (1 + trail[i]))
            if held >= max_hold or gave_back:
                s = 0.0
        if s == 0.0 and thr[i] == thr[i] and vz[i] == vz[i] and vz[i] > 1.5:
            if ret[i] > thr[i]:
                s, held, best = 1.0, 0, c[i]
            elif ret[i] < -thr[i]:
                s, held, best = -1.0, 0, c[i]
        pos[i] = s
    return _series(df, pos)


def fast_breakout(df, entry, exit):
    """Short-term breakout: new `entry`-day high/low on above-average volume,
    out on the opposite `exit`-day extreme. Quick in, quick out."""
    c = df["close"]
    hi = df["high"].rolling(n_bars(df, entry)).max().shift(1)
    lo = df["low"].rolling(n_bars(df, entry)).min().shift(1)
    xhi = df["high"].rolling(n_bars(df, exit)).max().shift(1)
    xlo = df["low"].rolling(n_bars(df, exit)).min().shift(1)
    vz = volume_z(df, 30)
    return _series(df, _state(((c > hi) & (vz > 1)).values, (c < xlo).values,
                              ((c < lo) & (vz > 1)).values, (c > xhi).values))


SHORT_TERM = [
    Strategy("pump_rider", "short_term", pump_rider,
             {"burst_days": [0.5, 1, 2], "z": [1.5, 2.5], "hold_days": [1, 3, 7]},
             "Pump/dump rider with trailing exit"),
    Strategy("fast_breakout", "short_term", fast_breakout,
             {"entry": [3, 5, 10], "exit": [1, 2]},
             "Fast volume breakout"),
]
STRATEGY_BY_NAME.update({s.name: s for s in SHORT_TERM})

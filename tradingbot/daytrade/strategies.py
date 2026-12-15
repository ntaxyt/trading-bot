"""Intraday strategy library: well-known, published day-trading methods.

Every strategy is a small pure function `f(df, **params) -> pd.Series` of
target positions in [-1, 1], decided at each bar's CLOSE using only that bar
and earlier ones (no look-ahead; tests/test_daytrade_strategies.py checks it
by cutting the data short and comparing). The simulator acts on bar t's
target during bar t+1.

  vwap_snap        Mean reversion to the session VWAP or a 20-bar Bollinger
                   mean after a stretch of k standard deviations.
  session_breakout Opening-range breakout of the Asia / London / New York
                   session, only with above-normal volume; flat by session end
                   or if price falls back through the middle of the range.
  momentum_burst   A wide-range, high-volume bar that closes near its extreme:
                   join the move for a short, fixed time.
  sweep_reversal   Liquidity sweep: price wicks through a recent high/low (stop
                   hunt) and closes back inside, so fade it toward the middle.
  regime_switch    Regime filter (ADX + efficiency ratio + realised-vol
                   percentile): mean reversion in chop, momentum in trends,
                   sit out when volatility is extreme or dead.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd
from numba import njit

# ----------------------------------------------------------------- helpers

def bars_per_hour(index: pd.DatetimeIndex) -> int:
    step = pd.Series(index[:200]).diff().median().total_seconds()
    return max(1, int(round(3600 / step)))


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()],
                   axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def session_vwap(df: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series]:
    """UTC-day anchored VWAP, its volume-weighted std band width, and the bar
    number inside the session. Uses bars up to and including the current one."""
    day = df.index.floor("D")
    tp = (df["high"] + df["low"] + df["close"]) / 3
    v = df["volume"]
    g = day.asi8  # integer day key
    cv = v.groupby(g).cumsum()
    vwap = (tp * v).groupby(g).cumsum() / cv
    var = (tp * tp * v).groupby(g).cumsum() / cv - vwap ** 2
    sd = np.sqrt(var.clip(lower=0))
    nbar = v.groupby(g).cumcount()
    return vwap, sd, nbar


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    up = h.diff()
    dn = -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    ndm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    a = atr(df, n)
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / a
    ndi = 100 * ndm.ewm(alpha=1 / n, adjust=False).mean() / a
    dx = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def efficiency_ratio(c: pd.Series, n: int) -> pd.Series:
    """Kaufman's efficiency ratio: 1 = straight line, 0 = pure noise."""
    noise = c.diff().abs().rolling(n).sum()
    return ((c - c.shift(n)).abs() / noise.replace(0, np.nan)).fillna(0.0)


@njit(cache=True)
def _hold(el, es, xl, xs, max_hold):
    """Turn entry / exit flags into a held position (+1 / -1 / 0)."""
    n = len(el)
    out = np.zeros(n)
    pos = 0
    held = 0
    for i in range(n):
        if pos == 1 and (xl[i] or held >= max_hold):
            pos = 0
        elif pos == -1 and (xs[i] or held >= max_hold):
            pos = 0
        if pos == 0:
            if el[i]:
                pos, held = 1, 0
            elif es[i]:
                pos, held = -1, 0
        out[i] = pos
        if pos != 0:
            held += 1
    return out


def _held(df, el, es, xl, xs, max_hold) -> pd.Series:
    f = lambda s: np.asarray(pd.Series(s, index=df.index).fillna(False), dtype=np.bool_)
    return pd.Series(_hold(f(el), f(es), f(xl), f(xs), int(max_hold)), index=df.index)


# ------------------------------------------------------------- strategies

def vwap_snap(df: pd.DataFrame, k: float = 2.5, anchor: str = "vwap",
              n: int = 20, max_hold_h: float = 8) -> pd.Series:
    c = df["close"]
    bph = bars_per_hour(df.index)
    if anchor == "vwap":
        mid, sd, nbar = session_vwap(df)
        ready = nbar >= bph  # skip the first hour: the band is too narrow
    else:
        mid = c.rolling(n).mean()
        sd = c.rolling(n).std()
        ready = sd.notna()
    lo, hi = mid - k * sd, mid + k * sd
    el = ready & (c < lo)
    es = ready & (c > hi)
    return _held(df, el, es, c >= mid, c <= mid, max_hold_h * bph)


SESSIONS = {"asia": 0, "london": 7 * 60, "ny": 13 * 60 + 30}  # UTC minutes


@njit(cache=True)
def _orb(m_since, sid, h, l, c, vol_ok, bar_min, range_min, hold_min):
    n = len(c)
    out = np.zeros(n)
    cur = -1
    valid = False
    traded = False
    hi = lo = 0.0
    pos = 0
    for i in range(n):
        m = m_since[i]
        if sid[i] != cur:
            cur = sid[i]
            valid = m < bar_min  # this session's first bar is present
            traded = False
            pos = 0
            hi, lo = h[i], l[i]
        elif m < range_min:
            hi = max(hi, h[i])
            lo = min(lo, l[i])
        if m + bar_min >= hold_min:  # session window over: be flat
            pos = 0
        elif valid and m + bar_min > range_min:  # opening range complete
            mid = 0.5 * (hi + lo)
            if pos == 1 and c[i] < mid:
                pos = 0
            elif pos == -1 and c[i] > mid:
                pos = 0
            if pos == 0 and not traded and vol_ok[i]:
                if c[i] > hi:
                    pos, traded = 1, True
                elif c[i] < lo:
                    pos, traded = -1, True
        out[i] = pos
    return out


def session_breakout(df: pd.DataFrame, session: str = "london", range_min: int = 60,
                     vol_mult: float = 1.5, hold_h: float = 6) -> pd.Series:
    bar_min = int(round(60 / bars_per_hour(df.index)))
    epoch_min = ((df.index - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(minutes=1)).values
    rel = epoch_min - SESSIONS[session]
    sid = (rel // 1440).astype(np.int64)
    m_since = (rel % 1440).astype(np.int64)
    v = df["volume"]
    vol_ok = (v > vol_mult * v.shift(1).rolling(96).mean()).fillna(False).values
    out = _orb(m_since, sid, df["high"].values, df["low"].values, df["close"].values,
               vol_ok.astype(np.bool_), bar_min, int(range_min), int(hold_h * 60))
    return pd.Series(out, index=df.index)


def momentum_burst(df: pd.DataFrame, range_mult: float = 2.0, vol_mult: float = 2.0,
                   hold_h: float = 1) -> pd.Series:
    h, l, c, v = df["high"], df["low"], df["close"], df["volume"]
    rng = (h - l).replace(0, np.nan)
    big = rng > range_mult * atr(df).shift(1)
    loud = v > vol_mult * v.shift(1).rolling(96).mean()
    el = big & loud & ((c - l) / rng >= 0.75)
    es = big & loud & ((h - c) / rng >= 0.75)
    return _held(df, el, es, es, el, hold_h * bars_per_hour(df.index))


def sweep_reversal(df: pd.DataFrame, lookback_h: float = 12, hold_h: float = 4,
                   wick: float = 0.5) -> pd.Series:
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    n = int(lookback_h * bars_per_hour(df.index))
    plo = l.shift(1).rolling(n).min()
    phi = h.shift(1).rolling(n).max()
    rng = (h - l).replace(0, np.nan)
    el = (l < plo) & (c > plo) & ((np.minimum(o, c) - l) / rng >= wick)
    es = (h > phi) & (c < phi) & ((h - np.maximum(o, c)) / rng >= wick)
    mid = 0.5 * (plo + phi)
    return _held(df, el, es, c >= mid, c <= mid, hold_h * bars_per_hour(df.index))


def regime(df: pd.DataFrame, adx_trend: float = 25, adx_chop: float = 20) -> pd.Series:
    """+1 trend, -1 chop, 0 sit out (extreme or dead volatility, or unclear)."""
    bph = bars_per_hour(df.index)
    a = adx(df)
    er = efficiency_ratio(df["close"], 4 * bph)
    rv = np.log(df["close"]).diff().rolling(24 * bph).std()
    pct = rv.rolling(30 * 24 * bph, min_periods=7 * 24 * bph).rank(pct=True)
    calm_enough = (pct > 0.05) & (pct < 0.95)
    out = np.where(calm_enough & (a > adx_trend) & (er > 0.3), 1,
                   np.where(calm_enough & (a < adx_chop) & (er < 0.3), -1, 0))
    return pd.Series(out, index=df.index)


def regime_switch(df: pd.DataFrame, mr_k: float = 2.5, trend_leg: str = "burst") -> pd.Series:
    reg = regime(df)
    mr = vwap_snap(df, k=mr_k)
    if trend_leg == "burst":
        tr = momentum_burst(df, range_mult=2.0, vol_mult=2.0, hold_h=2)
    else:
        tr = session_breakout(df, session=trend_leg)
    return pd.Series(np.where(reg < 0, mr, np.where(reg > 0, tr, 0.0)), index=df.index)


# ---------------------------------------------------------------- registry

def _grid(**axes) -> list[dict]:
    keys = list(axes)
    out = [{}]
    for k in keys:
        out = [{**d, k: v} for d in out for v in axes[k]]
    return out


@dataclass
class Strategy:
    name: str
    func: Callable
    grid: list = field(default_factory=list)
    plain: str = ""

    def signal(self, df, params) -> pd.Series:
        return self.func(df, **params).reindex(df.index).fillna(0.0).clip(-1, 1)


STRATEGIES = [
    Strategy("vwap_snap", vwap_snap,
             _grid(anchor=["vwap", "bb"], k=[2.0, 2.5, 3.0]),
             "Snap-back: buy sharp dips / sell sharp pops back to the day's average price"),
    Strategy("session_breakout", session_breakout,
             _grid(session=["asia", "london", "ny"], range_min=[30, 60]),
             "Session breakout: join a break of the first 30-60 min range of Asia/London/NY, with volume"),
    Strategy("momentum_burst", momentum_burst,
             _grid(range_mult=[2.0, 3.0], vol_mult=[2.0, 3.0], hold_h=[1, 4]),
             "Momentum burst: a big, loud candle that closes at its extreme; ride it briefly"),
    Strategy("sweep_reversal", sweep_reversal,
             _grid(lookback_h=[4, 12, 24], hold_h=[2, 6]),
             "Liquidity sweep: price pokes through a recent high/low and snaps back; fade it"),
    Strategy("regime_switch", regime_switch,
             _grid(mr_k=[2.0, 2.5], trend_leg=["burst", "london", "ny"]),
             "Regime filter: snap-back in choppy markets, momentum in trends, sit out in chaos"),
]
BY_NAME = {s.name: s for s in STRATEGIES}

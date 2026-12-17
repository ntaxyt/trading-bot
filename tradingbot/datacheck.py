"""Market-data safety checks. Bad prices are the most expensive bug a trading
bot can have, so every candle series is checked before the bot acts on it:

* sanity   - broken candles (high below low, zero/negative/NaN prices) are removed,
             and one-candle price glitches that instantly reverse are removed
* gaps     - missing candles are found and reported
* fresh    - is the newest closed candle recent enough to trade on?
* agree    - two different exchanges must show (nearly) the same prices
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

GLITCH_MOVE = 0.35        # a 35%+ one-candle jump...
GLITCH_REVERT = 0.5       # ...that reverses at least half within the next candle
MAX_STALE_BARS = 2        # real trading refuses data older than this many candles
DISAGREE_WARN = 0.005     # exchanges differ by more than 0.5%: warn
DISAGREE_BLOCK = 0.03     # more than 3%: something is wrong, don't trade on it


class DataError(RuntimeError):
    """The price data is not safe to trade on."""


@dataclass
class Report:
    removed: int = 0
    gaps: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def text(self) -> str:
        return "; ".join(self.warnings) if self.warnings else "ok"


def sanity(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Drop broken candles. Returns (clean frame, number removed)."""
    n0 = len(df)
    out = df[~df.index.duplicated(keep="last")].sort_index()
    out = out.replace([np.inf, -np.inf], np.nan)
    ok = out[["open", "high", "low", "close"]].notna().all(axis=1) & (out[["open", "high", "low", "close"]] > 0).all(axis=1)
    ok &= out["high"] >= out["low"]
    ok &= out["high"] >= out[["open", "close"]].max(axis=1) * (1 - 1e-9)
    ok &= out["low"] <= out[["open", "close"]].min(axis=1) * (1 + 1e-9)
    ok &= out["volume"].fillna(0) >= 0
    out = out[ok]
    # one-candle glitch: price jumps and (almost) fully reverses on the next candle
    for _ in range(3):
        c = out["close"]
        jump = c / c.shift(1) - 1
        back = c.shift(-1) / c - 1
        bad = (jump.abs() > GLITCH_MOVE) & (back * np.sign(jump) < -GLITCH_REVERT * jump.abs())
        if not bad.any():
            break
        out = out[~bad]
    return out, n0 - len(out)


def find_gaps(df: pd.DataFrame, bar: pd.Timedelta) -> list:
    """Start times of missing candles inside the series."""
    if len(df) < 2:
        return []
    full = pd.date_range(df.index[0], df.index[-1], freq=bar)
    return list(full.difference(df.index))


def bars_behind(df: pd.DataFrame, bar: pd.Timedelta, now: pd.Timestamp | None = None) -> int:
    """How many closed candles are missing at the end (0 = up to date)."""
    now = now or pd.Timestamp.now(tz="UTC")
    last_closed_open = now.floor(bar) - bar
    if df.empty:
        return 10**6
    return max(0, int((last_closed_open - df.index[-1]) / bar))


def check_fresh(df: pd.DataFrame, bar: pd.Timedelta, name: str = "",
                now: pd.Timestamp | None = None, max_stale: int = MAX_STALE_BARS):
    late = bars_behind(df, bar, now)
    if late > max_stale:
        raise DataError(f"{name or 'Price'} data is {late} candles out of date "
                        f"(newest {df.index[-1]:%Y-%m-%d %H:%M} UTC). Not trading on old prices.")


def compare(a: pd.DataFrame, b: pd.DataFrame) -> dict:
    """How far apart two exchanges' closing prices are on shared candles."""
    idx = a.index.intersection(b.index)
    if len(idx) == 0:
        return {"n": 0, "max": 0.0, "median": 0.0, "latest": 0.0}
    d = (a.loc[idx, "close"] / b.loc[idx, "close"] - 1).abs()
    return {"n": len(idx), "max": float(d.max()), "median": float(d.median()), "latest": float(d.iloc[-1])}


def cross_check(a: pd.DataFrame, b: pd.DataFrame, a_name: str, b_name: str,
                warn: float = DISAGREE_WARN, block: float = DISAGREE_BLOCK) -> str | None:
    """None if the sources agree. A warning text if they differ a bit.
    Raises DataError if the NEWEST candle differs by more than `block`."""
    c = compare(a, b)
    if c["n"] < 3:
        return None
    if c["latest"] > block:
        raise DataError(f"{a_name} and {b_name} disagree by {c['latest']:.1%} on the newest price. "
                        "One of them is wrong, so the bot won't trade until they agree.")
    if c["median"] > warn or c["latest"] > warn:
        return f"{a_name} vs {b_name} differ by {max(c['median'], c['latest']):.2%}"
    return None


def clean(df: pd.DataFrame, bar: pd.Timedelta) -> tuple[pd.DataFrame, Report]:
    out, removed = sanity(df)
    rep = Report(removed=removed, gaps=find_gaps(out, bar))
    if removed:
        rep.warnings.append(f"{removed} broken candle(s) removed")
    if rep.gaps:
        rep.warnings.append(f"{len(rep.gaps)} missing candle(s)")
    return out, rep

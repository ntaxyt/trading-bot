"""Market-reading tools: trend, momentum, volatility, volume and regime.

All functions only use past data (each value is known at that bar's close).
Lookbacks are in DAYS so they mean the same thing on any candle size.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .backtest import bar_seconds


def bars_per_day(df: pd.DataFrame) -> float:
    return 86400 / bar_seconds(df.index)


def n_bars(df: pd.DataFrame, days: float) -> int:
    return max(1, int(round(days * bars_per_day(df))))


def sma(df, days, col="close"):
    return df[col].rolling(n_bars(df, days)).mean()


def momentum(df, days):
    """Return over the last `days`."""
    return df["close"] / df["close"].shift(n_bars(df, days)) - 1


def rsi(series: pd.Series, n: int) -> pd.Series:
    d = series.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def daily_volatility(df, days=30):
    r = np.log(df["close"]).diff()
    bpd = bars_per_day(df)
    return r.rolling(n_bars(df, days)).std() * np.sqrt(bpd)


def efficiency_ratio(df, days):
    """Kaufman efficiency ratio: 1 = straight-line trend, 0 = pure chop."""
    n = n_bars(df, days)
    c = df["close"]
    net = (c - c.shift(n)).abs()
    path = c.diff().abs().rolling(n).sum()
    return net / path.replace(0, np.nan)


def volume_z(df, days=30):
    lv = np.log(df["volume"].replace(0, np.nan))
    n = n_bars(df, days)
    return (lv - lv.rolling(n).mean()) / lv.rolling(n).std()


def channel_position(df, days):
    """Where the close sits in its recent high-low range (0 = low, 1 = high)."""
    n = n_bars(df, days)
    hi = df["high"].rolling(n).max()
    lo = df["low"].rolling(n).min()
    return (df["close"] - lo) / (hi - lo).replace(0, np.nan)


def market_regime(df) -> pd.DataFrame:
    """Plain-language view of the market, used by the report and paper mode."""
    out = pd.DataFrame(index=df.index)
    above200 = df["close"] > sma(df, 200)
    mom30 = momentum(df, 30)
    out["trend"] = np.where(above200 & (mom30 > 0), "uptrend",
                   np.where(~above200 & (mom30 < 0), "downtrend", "sideways"))
    vol = daily_volatility(df, 30)
    vol_rank = vol.rolling(n_bars(df, 365), min_periods=n_bars(df, 90)).rank(pct=True)
    out["volatility"] = np.where(vol_rank > 0.8, "high",
                        np.where(vol_rank < 0.2, "low", "normal"))
    er = efficiency_ratio(df, 20)
    out["character"] = np.where(er > 0.3, "trending", "choppy")
    out["volume"] = np.where(volume_z(df) > 1, "heavy", np.where(volume_z(df) < -1, "light", "normal"))
    return out


def bot_activity(df) -> list[str]:
    """Caution flags for signs of bot-driven trading in a coin (ESTIMATES):
    heavy volume with almost no price movement (a wash-trading pattern) and
    sudden long wicks that snap back (a stop-hunting pattern)."""
    flags = []
    n = n_bars(df, 1)
    last = df.iloc[-n:]
    vz = volume_z(df, 30).iloc[-n:]
    vol = daily_volatility(df, 30).iloc[-1]
    move = abs(last["close"].iloc[-1] / last["open"].iloc[0] - 1)
    if vz.max() > 3 and vol == vol and move < 0.3 * vol:
        flags.append("Unusual volume with almost no price move (possible bot / wash trading)")
    rng = (df["high"] - df["low"]) / df["close"]
    typical = rng.rolling(n_bars(df, 30)).median().iloc[-1]
    body = (last["close"] - last["open"]).abs() / last["close"]
    wick = (rng.iloc[-n:] - body)
    if typical == typical and (wick > 4 * typical).any():
        flags.append("Sudden long wick that snapped back (possible stop-hunting bots)")
    return flags

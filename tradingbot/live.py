"""Up-to-date market data and "what would the bot do right now".

History comes from Binance's free archive (complete months); the current
month is topped up from a public exchange API via ccxt. No API keys needed.
"""
from __future__ import annotations

import pandas as pd

from .data import attach_funding
from .engine import RiskProfile
from .indicators import market_regime
from .research import ENSEMBLE, load_market
from .strategies import STRATEGY_BY_NAME
from .walkforward import make_candidates, walk_forward

INTERVAL = "4h"


def recent_candles(symbol: str, since: pd.Timestamp, exchange: str = "binance",
                   interval: str = INTERVAL) -> pd.DataFrame:
    import ccxt

    ex = getattr(ccxt, exchange)({"enableRateLimit": True})
    market = symbol.replace("USDT", "/USDT")
    rows, t = [], int(since.timestamp() * 1000)
    while True:
        batch = ex.fetch_ohlcv(market, interval, since=t, limit=1000)
        if not batch:
            break
        rows += batch
        if len(batch) < 2 or batch[-1][0] <= t:
            break
        t = batch[-1][0] + 1
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df.pop("time"), unit="ms", utc=True)
    return df[~df.index.duplicated()].sort_index()


def current_market(symbol: str, exchange: str = "binance", offline: bool = False) -> pd.DataFrame:
    """Full history + latest CLOSED candles."""
    df = load_market(symbol, INTERVAL)
    if offline:
        return df
    fresh = recent_candles(symbol, df.index[-1] + pd.Timedelta(hours=4), exchange)
    if not fresh.empty:
        now = pd.Timestamp.now(tz="UTC")
        fresh = fresh[fresh.index + pd.Timedelta(hours=4) <= now]  # drop the unfinished candle
        fresh["funding"] = df["funding"].iloc[-6:].mean()  # recent average funding
        df = pd.concat([df, fresh[df.columns]])
    return df


def ensemble_signal(df: pd.DataFrame, profile: RiskProfile, start: pd.Timestamp):
    """The recommended "trend team" signal from `start` on, with settings
    re-chosen every 90 days using only the previous 2 years (same as the tests).
    Returns (signal, {strategy: (settings, signal)})."""
    parts = {}
    for name in ENSEMBLE:
        cands = make_candidates(df, [STRATEGY_BY_NAME[name]])
        res = walk_forward(df, cands, profile, name, start)
        parts[name] = (res.choices[-1][1], res.signal)
    sig = sum(s for _, s in parts.values()) / len(parts)
    return sig, parts


def describe_now(symbol: str, df: pd.DataFrame, profile: RiskProfile, sig, parts) -> str:
    reg = market_regime(df).iloc[-1]
    last = df.index[-1]
    words = {1: "UP (long)", -1: "DOWN (short)", 0: "stay out"}
    lines = [f"{symbol.replace('USDT', '')}  price {df['close'].iloc[-1]:,.2f}  "
             f"(candle closed {last + pd.Timedelta(hours=4):%Y-%m-%d %H:%M} UTC)",
             f"  Market: {reg.trend}, {reg.character}, volatility {reg.volatility}, volume {reg.volume}"]
    for name, (label, s) in parts.items():
        v = s.iloc[-1]
        d = 1 if v > 0 else (-1 if v < 0 else 0)
        if d < 0 and not profile.allow_short:
            d = 0
        lines.append(f"    {label:<42} says {words[d]}")
    t = sig.iloc[-1]
    if t < 0 and not profile.allow_short:
        t = 0.0
    verdict = "BUY / hold long" if t > 0 else ("SELL short" if t < 0 else "no position")
    lines.append(f"  Team vote: {t:+.2f}  ->  {verdict} (size {abs(t):.0%} of the "
                 f"'{profile.name}' profile's normal position)")
    return "\n".join(lines)

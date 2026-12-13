"""Up-to-date market data and "what would the bot do right now".

Where the candles come from, fastest first (no API keys needed):
1. History already saved on this computer (data/ folder).
2. A public exchange API via ccxt: Binance, then Bybit, then OKX. About
   3.3 years of 4-hour candles is enough for the bot (2 years to choose
   settings + warm-up) and takes a few seconds to download.
The big 9-year archive is only needed for the research report.
"""
from __future__ import annotations

import time

import pandas as pd

from . import datacheck, feeds
from .data import DATA_DIR, attach_funding
from .engine import RiskProfile
from .indicators import market_regime
from .research import ENSEMBLE
from .strategies import STRATEGY_BY_NAME
from .walkforward import make_candidates, walk_forward

INTERVAL = "4h"
BAR = pd.Timedelta(hours=4)
HISTORY_DAYS = 1200
SOURCES = ["binance", "bybit", "okx"]
_exchanges: dict = {}


def _exchange(name):
    import ccxt

    if name not in _exchanges:
        ex = getattr(ccxt, name)({"enableRateLimit": True, "timeout": 20000})
        ex.options["fetchMarkets"] = {"types": ["spot"]}  # spot list only: faster, fewer calls
        _exchanges[name] = ex
    return _exchanges[name]


def recent_candles(symbol: str, since: pd.Timestamp, exchange: str = "binance",
                   interval: str = INTERVAL) -> pd.DataFrame:
    ex = _exchange(exchange)
    market = symbol.replace("USDT", "/USDT")
    rows, t = [], int(since.timestamp() * 1000)
    for _ in range(100):
        batch = ex.fetch_ohlcv(market, interval, since=t, limit=1000)
        if not batch:
            break
        rows += batch
        if len(batch) < 2 or batch[-1][0] <= t:
            break
        t = batch[-1][0] + 1
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df.pop("time"), unit="ms", utc=True)
    df.index.name = "time"
    return df[~df.index.duplicated()].sort_index().astype(float)


def _from_sources(symbol, since, prefer=None):
    """Candles from the first public exchange that answers."""
    order = ([prefer] if prefer in SOURCES else []) + [s for s in SOURCES if s != prefer]
    errors = []
    for name in order:
        try:
            df = recent_candles(symbol, since, name)
            if not df.empty:
                feeds.record(name, True, f"{symbol.replace('USDT', '')} 4-hour candles")
                df.attrs["source"] = name
                return df
            errors.append(f"{name}: no candles")
        except Exception as exc:  # noqa: BLE001 - try the next exchange
            errors.append(f"{name}: {type(exc).__name__} {str(exc)[:80]}")
            feeds.record(name, False, f"{type(exc).__name__}: {str(exc)[:120]}")
    print("Price sources failed: " + " | ".join(errors))
    raise RuntimeError("Couldn't reach Binance, Bybit or OKX. Check your internet connection.")


def _archive_cache(symbol):
    files = sorted(DATA_DIR.glob(f"spot_{symbol}_{INTERVAL}_*.csv"))
    if not files:
        return None
    df = pd.read_csv(files[-1], index_col=0, parse_dates=True)
    return df[["open", "high", "low", "close", "volume"]]


def _funding(symbol, index):
    files = sorted(DATA_DIR.glob(f"funding_{symbol}_8h_*.csv"))
    if files:
        return pd.read_csv(files[-1], index_col=0, parse_dates=True)
    return None  # attach_funding then uses the exchange default 0.01% / 8h


def price_history(symbol: str, prefer: str | None = None) -> pd.DataFrame:
    """Saved history + the newest candles from an exchange API."""
    DATA_DIR.mkdir(exist_ok=True)
    cache = DATA_DIR / f"api_{symbol}_{INTERVAL}.csv"
    parts = [p for p in (_archive_cache(symbol),) if p is not None]
    if cache.exists():
        parts.append(pd.read_csv(cache, index_col=0, parse_dates=True))
    have = pd.concat(parts) if parts else pd.DataFrame()
    if not have.empty:
        have = have[~have.index.duplicated(keep="last")].sort_index()
    oldest_needed = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=HISTORY_DAYS)
    since = have.index[-1] + BAR if len(have) and have.index[-1] > oldest_needed else oldest_needed
    try:
        fresh = _from_sources(symbol, since, prefer)
    except RuntimeError:
        if have.empty:
            raise
        fresh = pd.DataFrame()  # offline for now: keep working with what we have
    source = fresh.attrs.get("source", "saved data") if not fresh.empty else "saved data"
    if not fresh.empty:
        api = pd.concat([pd.read_csv(cache, index_col=0, parse_dates=True), fresh]) if cache.exists() else fresh
        api = api[~api.index.duplicated(keep="last")].sort_index()
        api = api[api.index >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=HISTORY_DAYS + 400)]
        api.to_csv(cache)
        have = pd.concat([have, fresh]) if not have.empty else fresh
        have = have[~have.index.duplicated(keep="last")].sort_index()
    now = pd.Timestamp.now(tz="UTC")
    out = have[have.index + BAR <= now]  # drop the unfinished candle
    out, rep = datacheck.clean(out, BAR)
    if not fresh.empty:
        _second_opinion(symbol, source, out, rep)
    out.attrs["source"] = source
    out.attrs["warnings"] = rep.warnings
    out.attrs["gaps"] = len(rep.gaps)
    return out


def _second_opinion(symbol, source, df, rep):
    """Ask a different exchange for the last ~10 days and compare. Prices that
    differ a lot block trading (DataError); small differences just warn.
    If no other exchange answers, that is fine: we still have the checks above."""
    since = df.index[-1] - pd.Timedelta(days=10)
    for name in [s for s in SOURCES if s != source]:
        try:
            other = recent_candles(symbol, since, name)
        except Exception:  # noqa: BLE001 - second opinion is best effort
            continue
        other = other[other.index + BAR <= pd.Timestamp.now(tz="UTC")]
        if other.empty:
            continue
        note = datacheck.cross_check(df, other, source, name)
        if note:
            rep.warnings.append(note)
        return


def current_market(symbol: str, exchange: str = "binance", offline: bool = False) -> pd.DataFrame:
    """Candles up to the latest CLOSED 4-hour bar, with funding attached."""
    if offline:
        from .research import load_market
        return load_market(symbol, INTERVAL)
    t0 = time.time()
    df = price_history(symbol, prefer=exchange)
    source = df.attrs.get("source", "")
    if len(df) < 6 * 200:
        raise RuntimeError(f"Only {len(df)} candles for {symbol}: not enough history yet (needs about 200 days).")
    warnings, gaps = df.attrs.get("warnings", []), df.attrs.get("gaps", 0)
    df = attach_funding(df, _funding(symbol, df.index))
    df.attrs["load_seconds"] = round(time.time() - t0, 1)
    df.attrs["source"] = source
    df.attrs["warnings"], df.attrs["gaps"] = warnings, gaps
    df.attrs["behind"] = datacheck.bars_behind(df, BAR)
    return df


def ensemble_signal(df: pd.DataFrame, profile: RiskProfile, start: pd.Timestamp):
    """The recommended "trend team" signal from `start` on, with settings
    re-chosen every 90 days using only the previous 2 years (same as the tests).
    Returns (signal, {strategy: (settings, signal)})."""
    parts = {}
    # A brand-new account starts "now", after the last closed candle: pick the
    # settings for the latest candle from the 2 years before it.
    start = min(pd.Timestamp(start), df.index[-1])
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

"""Live market view for one coin: candles, 24 h stats, order book and the market's latest trades.

Public data only (no keys). Tries the same exchanges as the bot's prices (Binance, then Bybit, then OKX)
and remembers which one answered, so the screen stays consistent.
"""
from __future__ import annotations

import threading
import time

TIMEFRAMES = {"15m": 15 * 60, "1h": 3600, "4h": 4 * 3600, "1d": 86400}
CANDLES = 200
_cache: dict = {}
_lock = threading.Lock()
_source: dict = {}          # coin -> exchange that worked last


def _sources():
    from . import live
    return list(live.SOURCES)


def _ex(name):
    from . import live
    return live._exchange(name)


def _cached(key, ttl, fn):
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _lock:
        _cache[key] = (now, val)
    return val


def clean(coin: str) -> str:
    c = "".join(ch for ch in str(coin).upper() if ch.isalnum())
    return c[:-4] if c.endswith("USDT") and len(c) > 4 else c


def _try(coin: str, fn):
    """Run fn(exchange, 'COIN/USDT') on the first exchange that answers."""
    order = _sources()
    if coin in _source:
        order = [_source[coin]] + [s for s in order if s != _source[coin]]
    errs = []
    for name in order:
        try:
            out = fn(_ex(name), f"{coin}/USDT")
            _source[coin] = name
            return name, out
        except Exception as exc:  # noqa: BLE001
            errs.append(f"{name}: {str(exc)[:80]}")
    raise RuntimeError("No exchange answered for " + coin + " (" + "; ".join(errs)[:200] + ")")


def candles(coin: str, tf: str = "1h") -> tuple[str, list]:
    coin, tf = clean(coin), tf if tf in TIMEFRAMES else "1h"

    def get():
        return _try(coin, lambda ex, m: ex.fetch_ohlcv(m, tf, limit=CANDLES))
    src, rows = _cached(("c", coin, tf), 20 if tf in ("15m", "1h") else 60, get)
    return src, [[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0)] for r in rows]


def live_parts(coin: str) -> dict:
    """Ticker, order book and the latest market trades (refreshed every few seconds)."""
    coin = clean(coin)

    def get():
        def fn(ex, m):
            t = ex.fetch_ticker(m)
            out = {"ticker": {"last": t.get("last"), "change_pct": t.get("percentage"), "high": t.get("high"),
                              "low": t.get("low"), "volume_usd": t.get("quoteVolume"), "bid": t.get("bid"),
                              "ask": t.get("ask")}}
            try:
                ob = ex.fetch_order_book(m, limit=10)
                out["book"] = {"bids": [[float(p), float(a)] for p, a, *_ in ob.get("bids", [])[:10]],
                               "asks": [[float(p), float(a)] for p, a, *_ in ob.get("asks", [])[:10]]}
            except Exception:  # noqa: BLE001
                out["book"] = {"bids": [], "asks": []}
            try:
                tr = ex.fetch_trades(m, limit=40)
                out["trades"] = [{"t": int(x["timestamp"] or 0), "side": x.get("side") or "",
                                  "price": float(x["price"]), "amount": float(x["amount"])}
                                 for x in sorted(tr, key=lambda x: x["timestamp"] or 0, reverse=True)[:40]]
            except Exception:  # noqa: BLE001
                out["trades"] = []
            return out
        return _try(coin, fn)
    src, out = _cached(("l", coin), 3, get)
    return {**out, "source": src}


def view(coin: str, tf: str = "1h", parts: str = "all") -> dict:
    coin = clean(coin)
    res = {"coin": coin, "tf": tf if tf in TIMEFRAMES else "1h", "at": time.time()}
    errors = []
    if parts in ("all", "candles"):
        try:
            res["source"], res["candles"] = candles(coin, tf)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc)[:200])
    if parts in ("all", "live"):
        try:
            res.update(live_parts(coin))
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc)[:200])
    if errors:
        res["error"] = errors[0]
    return res

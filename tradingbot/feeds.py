"""Keeps track of every data source: when it last worked, what it gave, and
the last error. Shown in the dashboard so you always know where numbers come
from and how fresh they are."""
from __future__ import annotations

import threading
import time

NAMES = {
    "binance": ("Binance", "https://www.binance.com", "Candles (prices) for the bot's coins"),
    "bybit": ("Bybit", "https://www.bybit.com", "Candles and live trading account"),
    "okx": ("OKX", "https://www.okx.com", "Candles (backup price source)"),
    "hyperliquid": ("Hyperliquid", "https://app.hyperliquid.xyz", "Top traders, their trades and positions"),
    "coingecko": ("CoinGecko", "https://www.coingecko.com", "Coin names, market caps, prices for the scanner"),
    "kucoin": ("KuCoin", "https://www.kucoin.com", "Scanner: prices and 24h volume"),
    "gate": ("Gate", "https://www.gate.io", "Scanner: prices and 24h volume"),
    "kraken": ("Kraken", "https://www.kraken.com", "Scanner: prices and 24h volume"),
    "coinbase": ("Coinbase", "https://www.coinbase.com", "Scanner: prices and 24h volume"),
    "mexc": ("MEXC", "https://www.mexc.com", "Scanner: prices and 24h volume"),
    "telegram": ("Telegram", "https://telegram.org", "Your phone alerts"),
}
_lock = threading.Lock()
_state: dict = {}


def record(key: str, ok: bool, detail: str = ""):
    now = time.time()
    with _lock:
        s = _state.setdefault(key, {"last_ok": None, "last_try": None, "error": "", "detail": ""})
        s["last_try"] = now
        if ok:
            s["last_ok"], s["error"], s["detail"] = now, "", detail or s["detail"]
        else:
            s["error"] = detail[:200]


def last_ok(key: str):
    return _state.get(key, {}).get("last_ok")


def snapshot() -> list[dict]:
    with _lock:
        out = []
        for key, s in _state.items():
            name, url, what = NAMES.get(key, (key, "", ""))
            out.append({"key": key, "name": name, "url": url, "what": what, **s,
                        "status": "ok" if s["last_ok"] and not s["error"] else ("error" if s["error"] else "idle")})
        return sorted(out, key=lambda x: x["name"])

"""Coin scanner: thousands of coins from many exchanges, searchable, with a
simple "worth a look?" trend score.

Where the data comes from (all public, no keys):
- Prices and 24h volume: Binance, Bybit, OKX, KuCoin, Gate, Kraken, Coinbase
  and MEXC (via ccxt), whichever answer.
- Names, market caps and 7/30-day changes: CoinGecko's free API.
- Trend score: 220 daily candles from Bybit (or OKX/Binance), scored with the
  same idea as the bot's trend team (5 simple trend checks voting).

Be careful: the score is a SIGNAL, not a promise. In our tests trend rules
worked on big coins (BTC, ETH, SOL, BNB) but were unreliable on small and meme
coins once fees were counted. The bot can only trade coins listed on Bybit.
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import safeio
from . import feeds
from .data import DATA_DIR
from .net import fetch_json

EXCHANGES = ["binance", "bybit", "okx", "kucoin", "gate", "kraken", "coinbase", "mexc"]
QUOTES = {"USDT", "USD", "USDC"}
STABLES = {"USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "PYUSD", "BUSD", "USDD", "EUR", "GBP",
           "USDS", "USD1", "RLUSD", "EURC", "USDP", "GUSD", "FRAX", "LUSD", "SUSD"}
GECKO = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc"
         "&per_page=250&page={page}&price_change_percentage=24h,7d,30d")
MIN_SCORE_VOLUME = 10e6     # only coins trading $10M+ a day get a trend score in the full scan
SCORE_TOP = 80              # ...and at most this many (by volume)
SMALL_CAP = 1e9             # below $1B market cap = "small coin" warning
SCAN_FILE = DATA_DIR / "scan.json"


# ------------------------------------------------------------------ fetching

def _ccxt(name):
    import ccxt
    ex = getattr(ccxt, name)({"enableRateLimit": True, "timeout": 20000})
    ex.options["fetchMarkets"] = {"types": ["spot"]}
    return ex


def exchange_tickers(name) -> dict:
    """{BASE: {price, volume_usd, change24}} for USD/USDT/USDC spot pairs."""
    ex = _ccxt(name)
    ex.load_markets()
    syms = [s for s, m in ex.markets.items()
            if m.get("spot") and m.get("active", True) is not False and m.get("quote") in QUOTES]
    tick = ex.fetch_tickers()
    out = {}
    for s in syms:
        t = tick.get(s)
        if not t or not t.get("last"):
            continue
        base = ex.markets[s]["base"].upper()
        vol = t.get("quoteVolume") or ((t.get("baseVolume") or 0) * t["last"])
        cur = out.get(base)
        if cur is None or vol > cur["volume_usd"]:
            out[base] = {"price": float(t["last"]), "volume_usd": float(vol or 0),
                         "change24": (t.get("percentage") or 0) / 100, "pair": s}
    return out


def gecko_markets(pages=4) -> dict:
    out = {}
    for page in range(1, pages + 1):
        rows = fetch_json(GECKO.format(page=page), timeout=30)
        for r in rows:
            sym = (r.get("symbol") or "").upper()
            if not sym or sym in out:  # same ticker used twice: keep the bigger coin
                continue
            out[sym] = {"name": r.get("name"), "rank": r.get("market_cap_rank"),
                        "market_cap": r.get("market_cap") or 0, "price": r.get("current_price"),
                        "change24": (r.get("price_change_percentage_24h_in_currency") or 0) / 100,
                        "change7d": (r.get("price_change_percentage_7d_in_currency") or 0) / 100,
                        "change30d": (r.get("price_change_percentage_30d_in_currency") or 0) / 100,
                        "image": r.get("image"), "gecko_id": r.get("id")}
        time.sleep(2.5)  # be polite to the free API
    return out


def daily_candles(base: str, prefer=("bybit", "okx", "binance", "kucoin", "gate", "mexc")) -> tuple[pd.DataFrame, str]:
    last = None
    for name in prefer:
        try:
            ex = _ccxt(name)
            ex.load_markets()
            pair = next((f"{base}/{q}" for q in ("USDT", "USDC", "USD") if f"{base}/{q}" in ex.markets), None)
            if not pair:
                continue
            rows = ex.fetch_ohlcv(pair, "1d", limit=220)
            if len(rows) < 60:
                continue
            df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])
            df.index = pd.to_datetime(df.pop("time"), unit="ms", utc=True)
            feeds.record(name, True, "daily candles for the scanner")
            return df.astype(float).iloc[:-1], name  # drop today's unfinished candle
        except Exception as exc:  # noqa: BLE001
            last = exc
            feeds.record(name, False, f"{type(exc).__name__}: {str(exc)[:120]}")
    raise RuntimeError(f"No daily prices for {base}" + (f" ({last})" if last else ""))


# ------------------------------------------------------------------ scoring

def trend_score(df: pd.DataFrame) -> dict:
    """5 simple trend checks on daily candles, each voting +1 (up) / -1 (down)."""
    c = df["close"]
    n = len(c)
    votes = {}
    sma50 = c.rolling(50).mean().iloc[-1]
    votes["Above 50-day average"] = 1 if c.iloc[-1] > sma50 else -1
    if n >= 101:
        sma100 = c.rolling(100).mean().iloc[-1]
        votes["50-day above 100-day average"] = 1 if sma50 > sma100 else -1
    votes["Up over 30 days"] = 1 if c.iloc[-1] > c.iloc[-31] else -1
    if n >= 91:
        votes["Up over 90 days"] = 1 if c.iloc[-1] > c.iloc[-91] else -1
    hi, lo = df["high"].iloc[-56:-1].max(), df["low"].iloc[-56:-1].min()
    pos = (c.iloc[-1] - lo) / (hi - lo) if hi > lo else 0.5
    votes["Near the top of its 55-day range"] = 1 if pos > 0.6 else (-1 if pos < 0.4 else 0)
    score = float(np.mean(list(votes.values())))
    rets = np.log(c).diff().dropna()
    vol = float(rets.iloc[-30:].std() * np.sqrt(365))
    peak = float(c.iloc[-90:].max())
    return {"score": round(score, 2), "votes": votes, "vol_year": round(vol, 3),
            "from_high": round(float(c.iloc[-1] / peak - 1), 4),
            "ret30": round(float(c.iloc[-1] / c.iloc[-31] - 1), 4),
            "ret90": round(float(c.iloc[-1] / c.iloc[-91] - 1), 4) if n >= 91 else None,
            "spark": [round(float(x), 8) for x in c.iloc[-90:]]}


def risk_label(vol_year):
    if vol_year is None:
        return "UNKNOWN"
    return "LOW" if vol_year < 0.5 else "MEDIUM" if vol_year < 0.9 else "HIGH" if vol_year < 1.5 else "VERY HIGH"


def verdict(score, coin) -> tuple[str, str]:
    if score is None:
        return "Not scored", ""
    small = (coin.get("market_cap") or 0) < SMALL_CAP
    if score >= 0.6:
        v = "Strong uptrend"
    elif score >= 0.2:
        v = "Uptrend"
    elif score > -0.2:
        v = "No clear trend"
    else:
        v = "Downtrend"
    notes = []
    if v.endswith("uptrend") or v == "Uptrend":
        notes.append("Worth a look" if not small else "Uptrend, but small coin: these signals were unreliable in our tests")
    if v == "Downtrend":
        notes.append("Avoid buying for now; the bot would stay out or short")
    return v, "; ".join(notes)


# ------------------------------------------------------------------ the scan

class Scanner:
    def __init__(self):
        self.coins: dict = {}
        self.updated = None
        self.state = "idle"
        self.progress = ""
        self.lock = threading.Lock()
        try:
            d = safeio.read_json(SCAN_FILE, None) or {}
            self.coins, self.updated = d["coins"], d["updated"]
        except Exception:
            pass

    def run(self, exchanges=EXCHANGES, score_top=SCORE_TOP):
        if self.state == "running":
            return
        self.state, t0 = "running", time.time()
        try:
            self.progress = "Getting prices from exchanges..."
            per_ex = {}

            def one(name):
                try:
                    d = exchange_tickers(name)
                    feeds.record(name, True, f"{len(d)} coins' prices")
                    return name, d
                except Exception as exc:  # noqa: BLE001
                    feeds.record(name, False, f"{type(exc).__name__}: {str(exc)[:120]}")
                    return name, {}
            with ThreadPoolExecutor(6) as pool:
                for name, d in pool.map(one, exchanges):
                    if d:
                        per_ex[name] = d
            self.progress = "Getting names and market caps from CoinGecko..."
            try:
                gecko = gecko_markets()
                feeds.record("coingecko", True, f"{len(gecko)} coins")
            except Exception as exc:  # noqa: BLE001
                gecko = {}
                feeds.record("coingecko", False, f"{type(exc).__name__}: {str(exc)[:120]}")
            if not per_ex and not gecko:
                raise RuntimeError("No exchange or CoinGecko answered. Check your internet.")
            coins = merge(per_ex, gecko)
            if "bybit" not in per_ex:  # Bybit didn't answer: we can't tell what it lists
                for c in coins.values():
                    c["on_bybit"] = None
            cand = sorted((c for c in coins.values() if c["on_bybit"] is not False and c["volume_usd"] >= MIN_SCORE_VOLUME),
                          key=lambda c: -c["volume_usd"])[:score_top]
            for i, c in enumerate(cand):
                self.progress = f"Scoring trends: {c['symbol']} ({i + 1} of {len(cand)})"
                try:
                    score_coin(c)
                except Exception as exc:  # noqa: BLE001
                    c["score_error"] = str(exc)[:120]
            with self.lock:
                self.coins = coins
                self.updated = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
            DATA_DIR.mkdir(exist_ok=True)
            safeio.write_json(SCAN_FILE, {"coins": coins, "updated": self.updated}, indent=None)
            self.state = "done"
            self.progress = (f"{len(coins):,} coins from {len(per_ex)} exchanges"
                             f"{' + CoinGecko' if gecko else ''}, {len(cand)} scored, in {time.time() - t0:.0f}s")
        except Exception as exc:
            self.state, self.progress = "failed", str(exc)
            raise

    SORTS = {"score": lambda c: (c.get("score") if c.get("score") is not None else None),
             "name": lambda c: (c.get("name") or c["symbol"]).lower(),
             "price": lambda c: c.get("price"),
             "volume": lambda c: c.get("volume_usd"),
             "change": lambda c: c.get("change24"),
             "change7d": lambda c: c.get("change7d"),
             "cap": lambda c: c.get("market_cap") or None,
             "risk": lambda c: ["LOW", "MEDIUM", "HIGH", "VERY HIGH"].index(c["risk"]) if c.get("risk") in
             ("LOW", "MEDIUM", "HIGH", "VERY HIGH") else None}
    # direction when the caller doesn't say: numbers biggest first, names A to Z, risk safest first
    ASC = {"name", "risk"}

    def search(self, q="", view="all", sort="score", limit=150, symbols=None, desc=None):
        q = q.strip().upper()
        with self.lock:
            rows = list(self.coins.values())
            known = dict(self.coins)
        if symbols is not None:  # an exact list (My coins, favourites): keep unknown ones as plain rows
            rows = [known.get(s) or {"symbol": s, "name": s, "exchanges": {}, "on_bybit": None, "volume_usd": 0,
                                     "price": None, "score": None, "verdict": "Not scored", "note": ""}
                    for s in dict.fromkeys(x.upper() for x in symbols)]
        if q:
            rows = [c for c in rows if q in c["symbol"] or q in (c.get("name") or "").upper()]
        if view == "buy":
            rows = [c for c in rows if (c.get("score") or -9) >= 0.2 and c["on_bybit"] is not False]
        elif view == "bybit":
            rows = [c for c in rows if c["on_bybit"] is not False]
        key = self.SORTS.get(sort, self.SORTS["score"])
        if desc is None:
            desc = sort not in self.ASC
        # biggest volume first as the tie-break; coins with no value for this column always go last
        rows.sort(key=lambda c: -(c.get("volume_usd") or 0))
        have = [c for c in rows if key(c) is not None]
        none = [c for c in rows if key(c) is None]
        have.sort(key=key, reverse=bool(desc))
        rows = have + none
        slim = [{k: v for k, v in c.items() if k not in ("spark", "votes")} for c in rows[:limit]]
        return {"coins": slim, "total": len(rows), "all": len(self.coins), "updated": self.updated,
                "state": self.state, "progress": self.progress, "sort": sort, "desc": bool(desc)}

    def coin(self, symbol):
        symbol = symbol.upper()
        with self.lock:
            c = dict(self.coins.get(symbol) or {"symbol": symbol, "exchanges": {}, "on_bybit": False,
                                                "volume_usd": 0})
        if c.get("score") is None or not c.get("spark"):
            try:
                score_coin(c)
            except Exception as exc:  # noqa: BLE001  (still show the coin's price and numbers without a trend score)
                if not c.get("exchanges") and not c.get("price"):
                    raise
                c["score_error"] = str(exc)[:160]
                c.setdefault("verdict", "Not scored")
            with self.lock:
                if symbol in self.coins:
                    self.coins[symbol].update(c)
        return c


def merge(per_ex: dict, gecko: dict) -> dict:
    coins = {}
    for ex, d in per_ex.items():
        for base, t in d.items():
            if base in STABLES:
                continue
            c = coins.setdefault(base, {"symbol": base, "exchanges": {}, "volume_usd": 0.0})
            c["exchanges"][ex] = {"price": t["price"], "volume_usd": round(t["volume_usd"]), "pair": t["pair"]}
            c["volume_usd"] += t["volume_usd"]
    for base, g in gecko.items():
        if base in STABLES:
            continue
        c = coins.setdefault(base, {"symbol": base, "exchanges": {}, "volume_usd": 0.0})
        c.update({k: v for k, v in g.items() if k not in ("price", "change24")})
        c["gecko_price"] = g["price"]
        c.setdefault("change24_gecko", g["change24"])
    for c in coins.values():
        ex = c["exchanges"]
        prices = [e["price"] for e in ex.values()]
        c["price"] = float(np.median(prices)) if prices else c.get("gecko_price")
        best = max(ex, key=lambda k: ex[k]["volume_usd"]) if ex else None
        c["change24"] = per_ex[best][c["symbol"]]["change24"] if best else c.get("change24_gecko", 0)
        c["on_bybit"] = "bybit" in ex
        c["volume_usd"] = round(c["volume_usd"])
        c.setdefault("name", c["symbol"])
        c["score"], c["verdict"], c["note"] = None, "Not scored", ""
    return coins


def score_coin(c):
    df, src = daily_candles(c["symbol"])
    s = trend_score(df)
    c.update(s)
    c["score_source"] = src
    c["scored_at"] = pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")
    c["risk"] = risk_label(s["vol_year"])
    c["verdict"], c["note"] = verdict(s["score"], c)
    return c

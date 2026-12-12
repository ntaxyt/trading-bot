"""Top traders from Hyperliquid's public data (no account or key needed).

Hyperliquid is an exchange whose accounts and trades are public by design,
so we can show real traders' results and open positions live.

Important: a leaderboard only shows who did well RECENTLY. Many leaders
were lucky, took huge risks, and later blew up (survivorship bias). That is
why every profile shows drawdown, a bot-or-human estimate and a risk rating.
"""
from __future__ import annotations

import json
import time
from collections import Counter

from . import feeds
from .net import fetch_json

import numpy as np
import pandas as pd

INFO_URL = "https://api.hyperliquid.xyz/info"
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
PROFILE_URL = "https://app.hyperliquid.xyz/explorer/address/{}"

_cache: dict = {}


def _fetch_hl(url, body=None):
    try:
        data = fetch_json(url, body, timeout=60)
    except Exception as exc:
        feeds.record("hyperliquid", False, f"{type(exc).__name__}: {exc}")
        raise
    feeds.record("hyperliquid", True, "leaderboard" if body is None else body.get("type", ""))
    return data


def _get(url, ttl=300):
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    data = _fetch_hl(url)
    _cache[url] = (time.time(), data)
    return data


def _post(body: dict, ttl=30):
    key = json.dumps(body, sort_keys=True)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    data = _fetch_hl(INFO_URL, body)
    _cache[key] = (time.time(), data)
    return data


# ------------------------------------------------------------ leaderboard

def parse_leaderboard(raw: dict) -> list[dict]:
    rows = []
    for r in raw.get("leaderboardRows", []):
        perf = {w: {k: float(v) for k, v in p.items()} for w, p in r.get("windowPerformances", [])}
        rows.append({"address": r["ethAddress"], "name": r.get("displayName") or "",
                     "account_value": float(r.get("accountValue") or 0), "perf": perf})
    return rows


def top_traders(n=25, window="month", min_account=100_000, raw=None) -> list[dict]:
    """Best traders by return over `window` (day, week, month, allTime), only
    accounts with at least `min_account` dollars and positive all-time profit
    (filters out tiny lucky accounts)."""
    rows = parse_leaderboard(raw if raw is not None else _get(LEADERBOARD_URL))
    ok = [r for r in rows if r["account_value"] >= min_account
          and r["perf"].get("allTime", {}).get("pnl", 0) > 0 and window in r["perf"]]
    ok.sort(key=lambda r: r["perf"][window]["roi"], reverse=True)
    return ok[:n]


# ------------------------------------------------------------ one trader

def positions(address: str, state=None) -> dict:
    st = state if state is not None else _post({"type": "clearinghouseState", "user": address})
    acct = float(st.get("marginSummary", {}).get("accountValue") or 0)
    pos = []
    for ap in st.get("assetPositions", []):
        p = ap.get("position", {})
        szi = float(p.get("szi") or 0)
        if not szi:
            continue
        value = float(p.get("positionValue") or 0)
        pos.append({"coin": p.get("coin"), "side": "long" if szi > 0 else "short", "size": szi,
                    "entry": float(p.get("entryPx") or 0), "value": value,
                    "pnl": float(p.get("unrealizedPnl") or 0),
                    "leverage": value / acct if acct else 0.0,
                    "liquidation": float(p["liquidationPx"]) if p.get("liquidationPx") else None})
    return {"account_value": acct, "positions": pos,
            "total_leverage": sum(abs(p["value"]) for p in pos) / acct if acct else 0.0}


def fill_stats(fills: list[dict]) -> dict:
    """Win rate etc. from recent fills (most recent ~2000)."""
    if not fills:
        return {"fills": 0}
    closes = [f for f in fills if float(f.get("closedPnl") or 0) != 0]
    pnl = np.array([float(f["closedPnl"]) for f in closes]) if closes else np.array([])
    t = np.array(sorted(int(f["time"]) for f in fills)) / 1000
    days = max((t[-1] - t[0]) / 86400, 1 / 24)
    return {"fills": len(fills), "closing_trades": len(closes),
            "win_rate": float((pnl > 0).mean()) if len(pnl) else None,
            "realized_pnl": float(pnl.sum()) if len(pnl) else 0.0,
            "avg_win": float(pnl[pnl > 0].mean()) if (pnl > 0).any() else 0.0,
            "avg_loss": float(pnl[pnl < 0].mean()) if (pnl < 0).any() else 0.0,
            "trades_per_day": len(fills) / days,
            "coins": Counter(f["coin"] for f in fills).most_common(5),
            "period_days": days}


def drawdown_from_portfolio(portfolio: list) -> float | None:
    """Approximate worst drop: biggest fall in cumulative profit, measured
    against the account size at that time (so deposits don't count)."""
    d = dict(portfolio) if portfolio else {}
    w = d.get("allTime") or d.get("month")
    if not w:
        return None
    pnl = np.array([float(v) for _, v in w.get("pnlHistory", [])])
    acct = np.array([float(v) for _, v in w.get("accountValueHistory", [])])
    if len(pnl) < 2 or len(acct) != len(pnl):
        return None
    peak = np.maximum.accumulate(pnl)
    base = np.maximum(acct + (peak - pnl), 1e-9)  # account value at the peak, roughly
    return float(np.min((pnl - peak) / base))


def bot_estimate(fills: list[dict]) -> dict:
    """Is this account run by a bot? An ESTIMATE from trading patterns:
    how often it trades, whether it trades around the clock, how regular the
    timing is, repeated identical order sizes and market-making behaviour."""
    if len(fills) < 20:
        return {"label": "Not enough data", "score": None, "reasons": []}
    t = np.array(sorted(int(f["time"]) for f in fills)) / 1000
    days = max((t[-1] - t[0]) / 86400, 1 / 24)
    per_day = len(fills) / days
    hours = pd.to_datetime(t, unit="s", utc=True).hour
    active_hours = len(set(hours))
    gaps = np.diff(t)
    gaps = gaps[gaps > 0]
    cv = float(gaps.std() / gaps.mean()) if len(gaps) > 5 and gaps.mean() > 0 else 9.0
    sizes = Counter(f["sz"] for f in fills)
    same_size = sizes.most_common(1)[0][1] / len(fills)
    maker = np.mean([not f.get("crossed", True) for f in fills])
    buys = np.mean([f.get("side") == "B" for f in fills])
    score, reasons = 0, []
    if per_day > 200:
        score += 35; reasons.append(f"{per_day:,.0f} trades a day (humans rarely exceed ~50)")
    elif per_day > 50:
        score += 20; reasons.append(f"{per_day:,.0f} trades a day")
    if active_hours >= 22 and days >= 2:
        score += 20; reasons.append(f"trades in {active_hours} of 24 hours (no sleep pattern)")
    if cv < 0.6:
        score += 15; reasons.append("very regular timing between trades")
    if same_size > 0.3:
        score += 15; reasons.append(f"{same_size:.0%} of orders have the exact same size")
    if maker > 0.8 and 0.35 < buys < 0.65:
        score += 25; reasons.append("mostly resting orders on both sides (market-making pattern)")
    score = min(score, 100)
    label = "Likely bot" if score >= 60 else ("Unclear" if score >= 35 else "Likely human")
    if not reasons:
        reasons.append("normal human-like pace and timing")
    return {"label": label, "score": score, "reasons": reasons}


def trader_profile(address: str, fills=None, state=None, portfolio=None) -> dict:
    fills = fills if fills is not None else _post({"type": "userFills", "user": address}, ttl=120)
    pos = positions(address, state)
    if portfolio is None:
        try:
            portfolio = _post({"type": "portfolio", "user": address}, ttl=600)
        except Exception:
            portfolio = None
    from .risk import rating
    dd = drawdown_from_portfolio(portfolio)
    return {"address": address, "link": PROFILE_URL.format(address), **pos,
            "stats": fill_stats(fills), "drawdown": dd, "bot": bot_estimate(fills),
            "risk_label": rating(100 * abs(dd or 0) / 10, pos["total_leverage"])}


def crowd_view(traders: list[dict], coins, max_traders=15, states=None) -> dict:
    """How the top traders are positioned in each coin right now."""
    out = {c: {"long": 0, "short": 0, "net_value": 0.0} for c in coins}
    for i, t in enumerate(traders[:max_traders]):
        try:
            p = positions(t["address"], states[i] if states else None)
        except Exception:
            continue
        for pos in p["positions"]:
            if pos["coin"] in out:
                out[pos["coin"]][pos["side"]] += 1
                out[pos["coin"]]["net_value"] += pos["value"] * (1 if pos["side"] == "long" else -1)
    return out

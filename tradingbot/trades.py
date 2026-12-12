"""Every trade the bot made, open and closed, with a small price chart each.

Paper trades come straight from the paper account's simulation (the same
numbers that move your paper balance). Real trades come from the orders the
bot sent to the exchange (live/orders.csv) plus its open positions.
"""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import pandas as pd

from .engine import EV_DAILY, EV_KILL, EV_LIQ, EV_STOP, EV_TARGET

EXIT_REASONS = [(EV_LIQ, "Liquidated"), (EV_STOP, "Stop loss hit"), (EV_KILL, "Kill switch"),
                (EV_DAILY, "Daily loss limit"), (EV_TARGET, "Daily profit target")]


def _chart(df: pd.DataFrame, i0: int, i1: int, stop: pd.Series | None = None, pad=12, max_pts=90) -> dict:
    a, b = max(0, i0 - pad), min(len(df) - 1, i1 + 2)
    seg = df.iloc[a:b + 1]
    step = max(1, int(np.ceil(len(seg) / max_pts)))
    idx = list(range(0, len(seg), step))
    if idx[-1] != len(seg) - 1:
        idx.append(len(seg) - 1)
    pts = seg.iloc[idx]
    out = {"t": [int(t.timestamp()) for t in pts.index], "p": [round(float(x), 8) for x in pts["close"]],
           "open_i": idx.index(min(idx, key=lambda j: abs(j - (i0 - a)))),
           "close_i": idx.index(min(idx, key=lambda j: abs(j - (i1 - a))))}
    if stop is not None:
        st = stop.iloc[a:b + 1].iloc[idx]
        out["stop"] = [round(float(x), 8) if x and x > 0 and np.isfinite(x) else None for x in st]
    return out


def from_sim(coin: str, df: pd.DataFrame, res, eq: pd.Series, start) -> list[dict]:
    """Cut the paper simulation into trades. `eq` is this coin's equity in USDT from `start`."""
    expo = res.exposure.reindex(df.index).fillna(0.0).values
    first = int(df.index.searchsorted(pd.Timestamp(start)))
    eqf = eq.reindex(df.index).ffill()
    side = np.sign(expo)
    trades, i, n = [], first, len(df)
    while i < n:
        if side[i] == 0:
            i += 1
            continue
        s, j = side[i], i
        while j + 1 < n and side[j + 1] == s:
            j += 1
        is_open = j == n - 1
        k = j if is_open else j + 1  # bar where the position ended
        before = eqf.iloc[i - 1] if i - 1 >= first and pd.notna(eqf.iloc[i - 1]) else eqf.iloc[i]
        flip = not is_open and side[k] == -s
        m = k  # settle: a stop's cost can post a bar after the position shows flat
        if not is_open and not flip:
            while m + 1 < n and side[m + 1] == 0:
                m += 1
        end_eq = eqf.iloc[j] if flip else eqf.iloc[m]  # on a flip, bar k already belongs to the new trade
        entry = float(res.entry.iloc[i]) if res.entry is not None and res.entry.iloc[i] > 0 else float(df["close"].iloc[i - 1] if i else df["close"].iloc[i])
        exit_px = float(df["close"].iloc[k])
        reason = "Still open"
        if not is_open:
            code = int(np.bitwise_or.reduce(res.events.values[k:min(m, k + 2) + 1].astype(int)))
            reason = next((t for c, t in EXIT_REASONS if code & c), None) or \
                ("Trend flipped" if side[k] == -s else "Trend team voted to exit")
        pnl = float(end_eq - before) if pd.notna(end_eq) and pd.notna(before) else 0.0
        stop_now = float(res.stop.iloc[j]) if res.stop is not None and res.stop.iloc[j] > 0 else 0.0
        trades.append({
            "id": f"{coin}-{df.index[i]:%Y%m%d%H%M}", "coin": coin, "side": "long" if s > 0 else "short",
            "open": bool(is_open), "opened": df.index[i].isoformat(),
            "closed": None if is_open else df.index[k].isoformat(),
            "entry": entry, "exit": None if is_open else exit_px, "price": float(df["close"].iloc[-1]) if is_open else exit_px,
            "stop": stop_now, "leverage": round(float(np.max(np.abs(expo[i:j + 1]))), 3),
            "size": round(float(abs(expo[j]) * (eqf.iloc[j] if pd.notna(eqf.iloc[j]) else 0)), 2),
            "pnl": round(pnl, 2), "pnl_pct": round(pnl / before, 5) if before else 0.0,
            "move_pct": round(float(s * ((exit_px if not is_open else df["close"].iloc[-1]) / entry - 1)), 5) if entry else 0.0,
            "why": f"The trend team voted {'long' if s > 0 else 'short'} at the 4-hour close.",
            "exit_reason": reason, "chart": _chart(df, i, k, res.stop),
        })
        i = k if not is_open and side[k] == -s else k + 1
    return trades


def from_orders(orders_csv: Path, frames: dict, positions: list[dict]) -> list[dict]:
    """Real-money trades from the exchange orders the bot sent."""
    rows = []
    if orders_csv.exists():
        with open(orders_csv, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    trades, cur = [], {}
    for r in rows:
        coin, qty, px, t = r["coin"], float(r["qty"]), float(r["price"]), pd.Timestamp(r["time_utc"])
        o = cur.get(coin)
        if r["reason"] in ("exit", "flip") and o:
            pnl = o["qty"] * (px - o["entry"])
            o.update(open=False, closed=t.isoformat(), exit=px, price=px, pnl=round(pnl, 2),
                     pnl_pct=round(pnl / (abs(o["qty"]) * o["entry"]), 5) if o["entry"] else 0.0,
                     move_pct=round(float(np.sign(o["qty"]) * (px / o["entry"] - 1)), 5),
                     exit_reason="Trend flipped" if r["reason"] == "flip" else "Trend team voted to exit")
            trades.append(o)
            cur.pop(coin)
        elif r["reason"] in ("enter", "flip") or (r["reason"] == "resize" and not o):
            q = qty if r["reason"] != "flip" else qty
            cur[coin] = {"id": f"{coin}-{t:%Y%m%d%H%M%S}", "coin": coin, "side": "long" if q > 0 else "short",
                         "open": True, "opened": t.isoformat(), "closed": None, "entry": px, "exit": None,
                         "price": px, "stop": 0.0, "qty": q, "size": round(abs(q) * px, 2), "leverage": None,
                         "pnl": 0.0, "pnl_pct": 0.0, "move_pct": 0.0,
                         "why": f"The trend team voted {'long' if q > 0 else 'short'} at the 4-hour close.",
                         "exit_reason": "Still open"}
        elif r["reason"] == "resize" and o:
            o["qty"] += qty
    live = {p["coin"]: p for p in positions}
    for coin, o in cur.items():
        p = live.get(coin)
        if not p:  # closed on the exchange (stop loss) without an exit order from the bot
            o.update(open=False, exit_reason="Stop loss hit (on the exchange)", closed=None)
            trades.append(o)
            continue
        px = float(p.get("price") or o["entry"])
        pnl = float(p["qty"]) * (px - float(p.get("entry") or o["entry"]))
        o.update(price=px, stop=float(p.get("stop") or 0), pnl=round(pnl, 2),
                 pnl_pct=round(pnl / (abs(p["qty"]) * o["entry"]), 5) if o["entry"] else 0.0,
                 move_pct=round(float(np.sign(p["qty"]) * (px / o["entry"] - 1)), 5) if o["entry"] else 0.0)
        trades.append(o)
    for t in trades:
        df = frames.get(t["coin"])
        if df is not None and len(df):
            i0 = int(df.index.searchsorted(pd.Timestamp(t["opened"])))
            i1 = len(df) - 1 if t["open"] or not t["closed"] else int(df.index.searchsorted(pd.Timestamp(t["closed"])))
            i0 = min(i0, len(df) - 1)
            t["chart"] = _chart(df, i0, max(i0, min(i1, len(df) - 1)))
    return trades


def summary(trades: list[dict]) -> dict:
    closed = [t for t in trades if not t["open"]]
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] <= 0]
    dur = [(pd.Timestamp(t["closed"]) - pd.Timestamp(t["opened"])).total_seconds() / 3600
           for t in closed if t.get("closed")]
    return {"open": sum(t["open"] for t in trades), "closed": len(closed),
            "win_rate": len(wins) / len(closed) if closed else None,
            "avg_win": float(np.mean([t["pnl"] for t in wins])) if wins else None,
            "avg_loss": float(np.mean([t["pnl"] for t in losses])) if losses else None,
            "best": max(closed, key=lambda t: t["pnl"])["pnl"] if closed else None,
            "worst": min(closed, key=lambda t: t["pnl"])["pnl"] if closed else None,
            "total": round(sum(t["pnl"] for t in closed), 2),
            "open_pnl": round(sum(t["pnl"] for t in trades if t["open"]), 2),
            "avg_hours": float(np.mean(dur)) if dur else None}


def bundle(trades: list[dict], limit=100) -> dict:
    trades = sorted(trades, key=lambda t: (not t["open"], t.get("closed") or t["opened"]), reverse=False)
    open_ = [t for t in trades if t["open"]]
    closed = sorted([t for t in trades if not t["open"]], key=lambda t: t.get("closed") or t["opened"], reverse=True)
    return {"open": open_, "closed": closed[:limit], "stats": summary(trades)}

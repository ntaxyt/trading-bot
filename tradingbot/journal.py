"""The bot's diary: one file per day in journal/ on your computer.

Each day remembers: starting and ending balance (paper and real), profit or
loss, every trade the bot opened or closed and why, safety events, the market
mood for each coin, the settings in use, achievements unlocked, and the
scanner's top picks. The dashboard turns it into a short outline per day.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
JOURNAL_DIR = ROOT / "journal"


def _path(day: str, base=None) -> Path:
    return (base or JOURNAL_DIR) / f"{day}.json"


def load_day(day: str, base=None) -> dict | None:
    try:
        return json.loads(_path(day, base).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save_day(d: dict, base=None):
    p = _path(d["date"], base)
    p.parent.mkdir(exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
    tmp.replace(p)


def new_day(day: str) -> dict:
    return {"date": day, "paper": {}, "real": {}, "trades": [], "events": [], "market": {},
            "settings": {}, "achievements": [], "picks": [], "positions": {}}


def today_utc() -> str:
    return pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")


def _money(acc: dict, balance: float, start_if_new: float):
    if balance is None:
        return
    if "start" not in acc:
        acc["start"] = round(float(start_if_new), 2)
    acc["end"] = round(float(balance), 2)
    acc["high"] = round(max(acc.get("high", balance), balance), 2)
    acc["low"] = round(min(acc.get("low", balance), balance), 2)
    acc["pnl"] = round(acc["end"] - acc["start"], 2)
    acc["pnl_pct"] = round(acc["end"] / acc["start"] - 1, 5) if acc["start"] else 0.0


def record(snapshot: dict, base=None, now: pd.Timestamp | None = None) -> dict:
    """Update today's page from a snapshot of the bot. Called after each update.

    snapshot keys: paper_balance, real_balance, positions {coin: {side, entry, price, stop, label}},
    market {coin: {trend, character, volatility, signal}}, settings {...}, picks [...]."""
    now = now or pd.Timestamp.now(tz="UTC")
    day = now.strftime("%Y-%m-%d")
    d = load_day(day, base) or new_day(day)
    prev = None
    if not d["paper"]:  # first update of the day: start from yesterday's close
        y = load_day((now - pd.Timedelta(days=1)).strftime("%Y-%m-%d"), base)
        prev = y
    pb = snapshot.get("paper_balance")
    _money(d["paper"], pb, (prev or {}).get("paper", {}).get("end", pb) if pb is not None else 0)
    rb = snapshot.get("real_balance")
    if rb is not None:
        _money(d["real"], rb, (prev or {}).get("real", {}).get("end", rb))
    t = now.isoformat(timespec="seconds")
    # Trades: compare positions with the last ones we saw (today or yesterday).
    before = d.get("positions") or (prev or {}).get("positions") or {}
    after = snapshot.get("positions") or {}
    for coin in sorted(set(before) | set(after)):
        b, a = before.get(coin), after.get(coin)
        if b and not a:
            d["trades"].append({"time": t, "coin": coin, "action": "closed", "side": b["side"],
                                "price": snapshot.get("prices", {}).get(coin), "entry": b.get("entry"),
                                "why": snapshot.get("close_reasons", {}).get(coin, "the trend team's vote changed")})
        elif a and not b:
            d["trades"].append({"time": t, "coin": coin, "action": "opened", "side": a["side"],
                                "price": a.get("entry"), "stop": a.get("stop"), "risk": a.get("label"),
                                "why": f"the trend team voted {a['side']}"})
        elif a and b and a["side"] != b["side"]:
            d["trades"].append({"time": t, "coin": coin, "action": "flipped", "side": a["side"],
                                "price": a.get("entry"), "why": "the trend reversed"})
    d["positions"] = after
    for coin, m in (snapshot.get("market") or {}).items():
        d["market"][coin] = {k: m.get(k) for k in ("trend", "character", "volatility", "signal", "price")}
    d["settings"] = snapshot.get("settings") or d["settings"]
    if snapshot.get("picks"):
        d["picks"] = snapshot["picks"][:5]
    d["updated"] = t
    save_day(d, base)
    return d


def add_event(text: str, base=None, now: pd.Timestamp | None = None, kind="note"):
    now = now or pd.Timestamp.now(tz="UTC")
    day = now.strftime("%Y-%m-%d")
    d = load_day(day, base) or new_day(day)
    if d["events"] and d["events"][-1]["text"] == text:
        return
    d["events"].append({"time": now.isoformat(timespec="seconds"), "text": text, "kind": kind})
    d["events"] = d["events"][-200:]
    if kind == "achievement":
        d["achievements"].append(text)
    save_day(d, base)


def backfill_from_log(log_csv: Path, start_money: float, base=None):
    """Create pages for past days from the paper balance history (older installs)."""
    if not log_csv.exists():
        return
    df = pd.read_csv(log_csv)
    s = pd.Series(df["balance"].astype(float).values, index=pd.to_datetime(df["time"], utc=True)).sort_index()
    prev = float(start_money)
    for day, g in s.groupby(s.index.strftime("%Y-%m-%d")):
        if load_day(day, base) is None:
            d = new_day(day)
            end = float(g.iloc[-1])
            d["paper"] = {"start": round(prev, 2), "end": round(end, 2), "high": round(float(g.max()), 2),
                          "low": round(float(g.min()), 2), "pnl": round(end - prev, 2),
                          "pnl_pct": round(end / prev - 1, 5) if prev else 0.0}
            d["events"].append({"time": g.index[0].isoformat(), "kind": "note",
                                "text": "Rebuilt from the balance history (the diary started later)."})
            save_day(d, base)
        prev = float(g.iloc[-1])


def list_days(base=None, limit=None) -> list[dict]:
    out = []
    for p in sorted((base or JOURNAL_DIR).glob("*.json"), reverse=True)[:limit]:
        d = load_day(p.stem, base)
        if d:
            out.append({"date": d["date"], "paper": d.get("paper", {}), "real": d.get("real", {}),
                        "trades": len(d.get("trades", [])), "outline": outline(d)[0]})
    return out


def _mood(market: dict) -> str:
    if not market:
        return ""
    ch = [m.get("character") for m in market.values()]
    vol = [m.get("volatility") for m in market.values()]
    trend = [m.get("trend") for m in market.values()]
    parts = []
    t = max(set(ch), key=ch.count)
    parts.append({"trending": "trending", "choppy": "choppy (no clear direction)"}.get(t, t or "mixed"))
    if "high" in vol:
        parts.append("with big swings")
    elif vol and all(v == "low" for v in vol):
        parts.append("and calm")
    ups = sum(1 for x in trend if x and "up" in x)
    downs = sum(1 for x in trend if x and "down" in x)
    if ups > downs:
        parts.append("mostly heading up")
    elif downs > ups:
        parts.append("mostly heading down")
    return "Markets were " + ", ".join(parts) + "."


def outline(d: dict) -> list[str]:
    """Plain-English summary of a day, first line = headline."""
    lines = []
    p = d.get("paper") or {}
    r = d.get("real") or {}
    for name, acc in (("Paper", p), ("Real", r)):
        if acc.get("start"):
            pnl, pct = acc.get("pnl", 0), acc.get("pnl_pct", 0)
            color = "Green" if pnl > 0.005 else "Red" if pnl < -0.005 else "Flat"
            lines.append(f"{name}: {color} day, {pnl:+,.2f} USDT ({pct * 100:+.2f}%), "
                         f"from {acc['start']:,.2f} to {acc['end']:,.2f}.")
    if not lines:
        lines.append("No balance recorded this day.")
    tr = d.get("trades", [])
    if tr:
        bits = [f"{x['action']} a {x['side'].upper()} on {x['coin']}" for x in tr[:6]]
        lines.append("The bot " + ", ".join(bits) + (" and more." if len(tr) > 6 else "."))
    else:
        held = d.get("positions") or {}
        lines.append("No new trades. " + (("Held " + ", ".join(f"a {v['side'].upper()} on {c}" for c, v in held.items()) + ".")
                                         if held else "It stayed out of the market."))
    mood = _mood(d.get("market") or {})
    if mood:
        lines.append(mood)
    safety = [e["text"] for e in d.get("events", []) if any(k in e["text"].lower() for k in
              ("loss limit", "kill switch", "profit target", "paused", "stopped", "started"))]
    if safety:
        lines.append("Also: " + "; ".join(safety[:3]) + ".")
    if d.get("achievements"):
        lines.append("Unlocked: " + ", ".join(d["achievements"]) + ".")
    return lines

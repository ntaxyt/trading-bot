"""Copy a top trader's NEW trades onto your account (opt-in, per trader).

Rules that keep you in control:
* Off by default. You switch it on per trader, after seeing a risk rating.
* Each copied trader gets at most `allocation_pct` of your max_money.
* Their position size is scaled to that allocation and capped at your
  mode's max leverage (and spot-only, no shorts, if futures aren't available).
* Every copied position gets a stop loss so one trade can't lose more than
  your risk_per_trade.
* Your daily loss limit, profit target and kill switch close copied trades
  too. Coins your own bot trades are skipped (one account can only hold one
  position per coin).
* Only changes made AFTER you start copying are mirrored.
"""
from __future__ import annotations

import json
from pathlib import Path

from .risk import rating
from .traders import positions

COPY_FILE = Path(__file__).resolve().parent.parent / "copy_traders.json"


def load(path: Path = COPY_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save(d: dict, path: Path = COPY_FILE):
    path.write_text(json.dumps(d, indent=1), encoding="utf-8")


def preview(profile: dict, allocation_pct: float, settings: dict, prof) -> dict:
    """Risk preview shown before you confirm copying a trader."""
    alloc = settings["max_money"] * allocation_pct / 100
    lev = min(profile.get("total_leverage", 0.0), prof.max_leverage)
    worst = abs(profile.get("drawdown") or 0)
    risk_pct = allocation_pct * max(worst, prof.risk_per_trade)  # % of your max_money
    label = rating(risk_pct, lev)
    if profile.get("bot", {}).get("label") == "Likely bot":
        label = {"LOW": "MEDIUM", "MEDIUM": "HIGH"}.get(label, label)
    return {"allocation": alloc, "their_leverage": profile.get("total_leverage", 0.0),
            "your_leverage_cap": prof.max_leverage, "worst_drop": profile.get("drawdown"),
            "could_lose": alloc * max(worst, prof.risk_per_trade), "label": label,
            "note": "Copying follows their future trades. Past results don't guarantee anything; "
                    "leaderboard winners often have big drops later."}


class Copier:
    def __init__(self, live_trader, path: Path = COPY_FILE, positions_fn=positions):
        self.lt, self.path, self.positions_fn = live_trader, path, positions_fn

    def step(self):
        lt = self.lt
        s = lt.settings()
        if not (s["live_enabled"] and lt.broker) or s["paused"] or lt.st.get("killed") or not lt._allowed(s):
            return
        from datetime import datetime, timezone
        if lt.st.get("halt_day") == datetime.now(timezone.utc).strftime("%Y-%m-%d"):
            return
        prof = lt.profile(s)
        cfg = load(self.path)
        for addr, c in cfg.items():
            if not c.get("enabled"):
                continue
            try:
                self._copy_one(addr, c, s, prof)
            except Exception as exc:
                lt.notify(f"Copy {c.get('name') or addr[:8]}: failed ({exc})")
        save(cfg, self.path)

    def _copy_one(self, addr, c, s, prof):
        lt, b = self.lt, self.lt.broker
        p = self.positions_fn(addr)
        acct = p["account_value"]
        now = {x["coin"]: x["value"] / acct if acct else 0.0 for x in p["positions"]}  # their leverage per coin
        seen = c.setdefault("seen", None)
        if seen is None:  # first look: remember, don't copy old trades
            c["seen"] = now
            lt.notify(f"Copying {c.get('name') or addr[:8]}: watching for their next trades.")
            return
        alloc = s["max_money"] * c.get("allocation_pct", 10) / 100
        for coin in set(now) | set(seen):
            if coin in s["coins"] or abs(now.get(coin, 0) - seen.get(coin, 0)) < 1e-6:
                continue
            try:
                price = b.price(coin)
            except Exception:
                continue  # coin not on your exchange
            lev = max(-prof.max_leverage, min(prof.max_leverage, now.get(coin, 0.0)))
            if lev < 0 and not prof.allow_short:
                lev = 0.0
            target = lev * alloc / price
            cur = b.position(coin)
            b.cancel_all(coin)
            if cur and (target == 0 or cur * target < 0):
                b.order(coin, -cur, reduce_only=True)
                lt.log_order(coin, -cur, price, f"copy-exit {addr[:8]}")
                cur = 0.0
            dq = b.round_qty(coin, target - cur) if target != cur else 0.0
            if dq and abs(dq) >= b.min_qty(coin):
                b.order(coin, dq, reduce_only=abs(target) < abs(cur), price=price)
                lt.log_order(coin, dq, price, f"copy {addr[:8]}")
            new = b.position(coin)
            st = lt.st["coins"].setdefault(coin, {"dir": 0, "stop": 0.0, "entry": 0.0, "stopped_dir": 0})
            if new:
                sd = min(0.5, prof.risk_per_trade / max(abs(lev), 1e-9))
                st.update(dir=1 if new > 0 else -1, entry=price,
                          stop=price * (1 - sd) if new > 0 else price * (1 + sd), copy=addr)
                b.place_stop(coin, new, st["stop"])
                lt.notify(f"Copied {c.get('name') or addr[:8]}: {coin} {'LONG' if new > 0 else 'SHORT'} "
                          f"~{abs(new) * price:,.2f} USDT, stop {st['stop']:,.6g}")
            else:
                st.update(dir=0, stop=0.0)
        c["seen"] = now

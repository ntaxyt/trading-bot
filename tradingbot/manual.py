"""Your own trades ("You"), next to the bot's ("Bot") and copied traders ("Copy").

* Paper: a separate pretend wallet (paper/manual.json, 1,000 USDT to start),
  spot only: buy and sell, with an optional stop loss.
* Real: market orders on your exchange through the same API key as the bot.
  Same daily loss limit and kill switch as the bot. A coin the bot (or a copied
  trader) holds can't also be traded by hand on the same account, because one
  account holds one position per coin. Withdrawals are impossible by design:
  the bot refuses API keys that can withdraw.
* Coaching: before each trade you get short tips (size, stop loss, chasing a
  pump, trading against the trend, overtrading, revenge trading). After a
  trade closes, a one-line lesson goes into the day journal.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd

from . import journal as J

ROOT = Path(__file__).resolve().parent.parent
PAPER_FILE = ROOT / "paper" / "manual.json"
FEE = 0.001  # spot taker fee, per side
START_CASH = 1000.0
_price_cache: dict[str, tuple[float, float]] = {}


# ---------------------------------------------------------------- prices
def live_price(coin: str) -> float:
    """Latest price for any coin (Bybit, then OKX, then Binance). Cached for 10 seconds."""
    coin = coin.upper()
    hit = _price_cache.get(coin)
    if hit and time.time() - hit[1] < 10:
        return hit[0]
    from .live import _exchange
    err = None
    for name in ("bybit", "okx", "binance"):
        try:
            px = float(_exchange(name).fetch_ticker(f"{coin}/USDT")["last"])
            _price_cache[coin] = (px, time.time())
            return px
        except Exception as exc:  # noqa: BLE001
            err = exc
    raise ValueError(f"Couldn't get a price for {coin} right now ({str(err)[:80]}).")


# ---------------------------------------------------------------- paper wallet
def load_paper(path: Path = PAPER_FILE) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"cash": START_CASH, "start": START_CASH, "holdings": {}, "trades": [], "log": []}


def save_paper(w: dict, path: Path = PAPER_FILE):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(w, indent=1), encoding="utf-8")
    tmp.replace(path)


def paper_value(w: dict, price_fn=None) -> float:
    price_fn = price_fn or live_price
    total = w["cash"]
    for coin, h in w["holdings"].items():
        try:
            total += h["qty"] * price_fn(coin)
        except Exception:  # noqa: BLE001
            total += h["qty"] * h["entry"]
    return total


def _now():
    return pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds")


def paper_buy(coin: str, usdt: float, stop_pct: float | None = None, price_fn=None,
              path: Path = PAPER_FILE) -> str:
    price_fn = price_fn or live_price
    coin = coin.upper()
    w = load_paper(path)
    usdt = float(usdt)
    if usdt <= 0:
        raise ValueError("Enter an amount above 0.")
    if usdt > w["cash"] + 1e-9:
        raise ValueError(f"You only have {w['cash']:,.2f} virtual USDT free.")
    px = price_fn(coin)
    qty = usdt * (1 - FEE) / px
    h = w["holdings"].get(coin)
    if h:  # average in
        tot = h["qty"] + qty
        h["entry"] = (h["entry"] * h["qty"] + px * qty) / tot
        h["qty"] = tot
        h["cost"] = h.get("cost", 0) + usdt
    else:
        h = w["holdings"][coin] = {"qty": qty, "entry": px, "opened": _now(), "cost": usdt, "stop": 0.0}
    if stop_pct:
        h["stop"] = px * (1 - float(stop_pct) / 100)
    w["cash"] -= usdt
    save_paper(w, path)
    return f"Bought {qty:.6g} {coin} at {px:,.6g} (simulated)."


def paper_sell(coin: str, fraction: float = 1.0, price_fn=None, reason="You sold",
               path: Path = PAPER_FILE, journal_base=None) -> dict:
    price_fn = price_fn or live_price
    coin = coin.upper()
    w = load_paper(path)
    h = w["holdings"].get(coin)
    if not h:
        raise ValueError(f"You don't hold any {coin} in your simulated wallet.")
    fraction = min(1.0, max(0.0, float(fraction)))
    px = price_fn(coin)
    qty = h["qty"] * fraction
    got = qty * px * (1 - FEE)
    cost = h.get("cost", h["qty"] * h["entry"]) * fraction
    pnl = got - cost
    w["cash"] += got
    t = {"coin": coin, "side": "long", "opened": h["opened"], "closed": _now(), "entry": h["entry"], "exit": px,
         "qty": qty, "size": round(cost, 2), "pnl": round(pnl, 2), "pnl_pct": round(pnl / cost, 5) if cost else 0.0,
         "exit_reason": reason, "stop": h.get("stop", 0.0)}
    w["trades"].append(t)
    if fraction >= 0.999:
        w["holdings"].pop(coin)
    else:
        h["qty"] -= qty
        h["cost"] = h.get("cost", 0) - cost
    save_paper(w, path)
    lesson_for(t, journal_base)
    return t


def check_paper_stops(price_fn=None, path: Path = PAPER_FILE) -> list[str]:
    price_fn = price_fn or live_price
    w = load_paper(path)
    out = []
    for coin, h in list(w["holdings"].items()):
        if h.get("stop"):
            try:
                px = price_fn(coin)
            except Exception:  # noqa: BLE001
                continue
            if px <= h["stop"]:
                t = paper_sell(coin, 1.0, price_fn=lambda c: px, reason="Stop loss hit", path=path)
                out.append(f"Your paper {coin} hit its stop loss: {t['pnl']:+,.2f} USDT.")
    return out


def log_paper_value(price_fn=None, path: Path = PAPER_FILE):
    price_fn = price_fn or live_price
    w = load_paper(path)
    w["log"] = (w.get("log") or [])[-2000:] + [{"time": _now(), "value": round(paper_value(w, price_fn), 2)}]
    save_paper(w, path)


def paper_trades(price_fn=None, path: Path = PAPER_FILE) -> list[dict]:
    price_fn = price_fn or live_price
    w = load_paper(path)
    out = []
    for t in w["trades"]:
        out.append({**t, "id": f"you-{t['coin']}-{t['closed']}", "open": False, "sleeve": "you",
                    "price": t["exit"], "move_pct": t["exit"] / t["entry"] - 1 if t["entry"] else 0.0,
                    "why": "You bought it yourself."})
    for coin, h in w["holdings"].items():
        try:
            px = price_fn(coin)
        except Exception:  # noqa: BLE001
            px = h["entry"]
        val = h["qty"] * px * (1 - FEE)
        pnl = val - h.get("cost", h["qty"] * h["entry"])
        out.append({"id": f"you-{coin}-{h['opened']}", "coin": coin, "side": "long", "open": True, "sleeve": "you",
                    "opened": h["opened"], "closed": None, "entry": h["entry"], "exit": None, "price": px,
                    "stop": h.get("stop", 0.0), "size": round(h.get("cost", 0), 2), "qty": h["qty"],
                    "pnl": round(pnl, 2), "pnl_pct": round(pnl / h["cost"], 5) if h.get("cost") else 0.0,
                    "move_pct": px / h["entry"] - 1, "why": "You bought it yourself.", "exit_reason": "Still open",
                    "leverage": 1.0})
    return out


# ---------------------------------------------------------------- real trades
def _real_guard(lt, coin):
    s = lt.settings()
    if not (s["live_enabled"] and lt.broker):
        raise ValueError("Switch to Real at the top first, and add your exchange key in Settings.")
    if lt.st.get("killed"):
        raise ValueError("The kill switch is on, so no new trades today. Check Bot status.")
    if lt.st.get("halt_day") == pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d"):
        raise ValueError("Today's loss limit was reached, so no new trades until tomorrow (UTC). This protects you.")
    c = lt.st.get("coins", {}).get(coin, {})
    if c.get("dir") and not c.get("manual"):
        who = "a trader you copy" if c.get("copy") else "the bot"
        raise ValueError(f"{who.capitalize()} already has a {coin} trade on this account. "
                         "One account holds one position per coin, so trade a different coin by hand.")
    return s


def real_buy(lt, coin: str, usdt: float, stop_pct: float | None = None) -> str:
    coin = coin.upper()
    s = _real_guard(lt, coin)
    if getattr(lt, "hold", False):
        raise ValueError("Hold on: the bot is finishing its safety check after starting (usually under a minute). "
                         "Try again shortly.")
    b = lt.broker
    usdt = float(usdt)
    if usdt <= 0:
        raise ValueError("Enter an amount above 0.")
    eq = b.equity(s["coins"])
    if usdt > eq:
        raise ValueError(f"That's more than your balance ({eq:,.2f} USDT).")
    px = b.price(coin)
    qty = b.round_qty(coin, usdt / px)
    if abs(qty) < b.min_qty(coin) or qty <= 0:
        raise ValueError(f"That's below {coin}'s minimum order size on the exchange.")
    b.order(coin, qty, price=px)
    lt.log_order(coin, qty, px, "manual")
    st = lt.st.setdefault("coins", {}).setdefault(coin, {"dir": 0, "stop": 0.0, "entry": 0.0, "stopped_dir": 0})
    st.update(dir=1, entry=px, manual=True)
    if stop_pct:
        st["stop"] = px * (1 - float(stop_pct) / 100)
        b.place_stop(coin, b.position(coin), st["stop"])
    lt.save()
    lt.notify(f"You bought {qty:.6g} {coin} (~{qty * px:,.2f} USDT) at {px:,.6g}"
              + (f", stop {st['stop']:,.6g}" if stop_pct else ", no stop loss"))
    return f"Bought {qty:.6g} {coin} at {px:,.6g}."


def real_sell(lt, coin: str, fraction: float = 1.0) -> str:
    coin = coin.upper()
    s = lt.settings()
    if not (s["live_enabled"] and lt.broker):
        raise ValueError("Switch to Real at the top first.")
    c = lt.st.get("coins", {}).get(coin, {})
    if c.get("dir") and not c.get("manual"):
        raise ValueError(f"That {coin} position belongs to the bot or a copied trader. Stop it from there.")
    b = lt.broker
    pos = b.position(coin)
    if not pos:
        raise ValueError(f"You don't hold {coin} on the exchange.")
    q = b.round_qty(coin, -pos * min(1.0, max(0.0, float(fraction))))
    b.cancel_all(coin)
    px = b.price(coin)
    b.order(coin, q, reduce_only=True)
    lt.log_order(coin, q, px, "manual-exit")
    if abs(q) >= abs(pos) * 0.999:
        c.update(dir=0, stop=0.0, manual=False)
    lt.save()
    return f"Sold {abs(q):.6g} {coin} at {px:,.6g}."


# ---------------------------------------------------------------- coaching
def tips(coin: str, usdt: float, wallet_value: float, *, stop_pct=None, change24=None, bot_lean=None,
         trades_today=0, last_loss_minutes=None, loss_used_pct=0.0) -> list[dict]:
    """Short, friendly coaching before a trade. level: warn (think twice) or info."""
    out = []
    share = usdt / wallet_value if wallet_value else 0
    if share > 0.25:
        out.append({"level": "warn", "text": f"This is {share:.0%} of your money in one coin. Many traders keep each trade under 10-20%, so one bad trade can't hurt too much."})
    if not stop_pct:
        out.append({"level": "warn", "text": "No stop loss. A stop sells automatically if the price drops to a level you choose, so a bad trade stays small. Try 5-10%."})
    elif usdt * float(stop_pct) / 100 > 0.02 * wallet_value:
        out.append({"level": "info", "text": f"If the stop hits you'd lose about {usdt * float(stop_pct) / 100:,.2f} USDT ({usdt * float(stop_pct) / 100 / wallet_value:.1%} of your money). Pros usually risk 1-2% per trade."})
    if change24 is not None and change24 > 0.15:
        out.append({"level": "warn", "text": f"{coin} is up {change24:.0%} in 24 hours. Buying after a big jump ('chasing a pump') often means buying near the top. Waiting for a calmer moment is usually safer."})
    if bot_lean is not None and bot_lean < -0.2:
        out.append({"level": "warn", "text": f"The trend check leans DOWN on {coin}. Buying against the trend works less often."})
    elif bot_lean is not None and bot_lean > 0.2:
        out.append({"level": "info", "text": f"The trend check leans UP on {coin}. That's in your favour, but no signal is a guarantee."})
    if trades_today >= 5:
        out.append({"level": "warn", "text": f"This would be trade #{trades_today + 1} today. Lots of trades add up in fees and often come from emotion. It's fine to sit out."})
    if last_loss_minutes is not None and last_loss_minutes < 60:
        out.append({"level": "warn", "text": "Your last trade lost money less than an hour ago. Jumping straight back in to win it back ('revenge trading') is a classic mistake. Take a breather."})
    if loss_used_pct >= 50:
        out.append({"level": "warn", "text": f"You've used {loss_used_pct:.0f}% of today's loss limit. Maybe call it a day."})
    if not out:
        out.append({"level": "info", "text": "Looks sensible: a modest size and a stop loss. Write down why you're buying, so you can learn from it later."})
    return out


GLOSSARY = {
    "Stop loss": "An automatic sell if the price falls to a level you set. It caps how much one trade can lose.",
    "Market order": "Buy or sell right now at the current price.",
    "Spot": "Buying the real coin. You can't lose more than you put in.",
    "Long / short": "Long earns when the price goes up. Short earns when it goes down (the bot only shorts in some modes).",
    "Fees": f"The exchange charges about {FEE:.1%} on each buy and each sell.",
    "Position size": "How much money is in one trade. Smaller sizes keep mistakes cheap while you learn.",
    "Trend": "The general direction of the price over weeks. Trading with the trend tends to work better than against it.",
}


def lesson_for(t: dict, journal_base=None):
    """One short lesson in the day journal after one of your trades closes."""
    pnl, pct = t["pnl"], t.get("pnl_pct", 0)
    held = (pd.Timestamp(t["closed"]) - pd.Timestamp(t["opened"])).total_seconds() / 3600
    if pnl < 0 and not t.get("stop"):
        msg = f"Lesson ({t['coin']}): a {pct:.1%} loss without a stop loss. Next time set a stop before you buy."
    elif pnl < 0 and t.get("exit_reason") == "Stop loss hit":
        msg = f"Lesson ({t['coin']}): your stop loss kept the loss to {pct:.1%}. That's the stop doing its job."
    elif pnl < 0:
        msg = f"Lesson ({t['coin']}): a {pct:.1%} loss. Losses are normal. What mattered is keeping them small."
    elif held < 2:
        msg = f"Lesson ({t['coin']}): a quick {pct:+.1%} win. Quick wins feel great, but check it was your plan and not luck."
    else:
        msg = f"Lesson ({t['coin']}): a {pct:+.1%} win held for {held:.0f} hours. Letting winners run is a good habit."
    try:
        J.add_event(msg, base=journal_base, kind="lesson")
    except Exception:  # noqa: BLE001
        pass
    return msg


# ---------------------------------------------------------------- comparing sleeves
def cumulative(trades: list[dict]) -> list[dict]:
    """Running total of closed-trade profit, for the You vs Bot chart."""
    closed = sorted([t for t in trades if not t["open"] and t.get("closed")], key=lambda t: t["closed"])
    tot, out = 0.0, []
    for t in closed:
        tot += t["pnl"]
        out.append({"time": t["closed"], "total": round(tot, 2)})
    return out

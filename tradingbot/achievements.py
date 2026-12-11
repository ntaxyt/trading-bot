"""Achievements and goals. Two categories: Paper money and Real money.

They reward DISCIPLINE and milestones (streaks, respecting limits, steady
growth). Nothing here rewards more risk, more leverage or more trading.
Each description says exactly what unlocks it; tests check that.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

ACH_FILE = Path(__file__).resolve().parent.parent / "achievements.json"


@dataclass
class Facts:
    """What the bot knows about one category (paper or real)."""
    daily: pd.Series            # balance at the end of each UTC day, starting balance first
    start: float                # starting balance
    limit_days: tuple = ()      # dates (YYYY-MM-DD) when the daily loss limit stopped trading
    kill_trips: int = 0         # times the kill switch tripped
    real_trades: int = 0        # real-money orders placed (testnet doesn't count)
    partial_last: bool = False  # last value is today's (unfinished) day

    @property
    def full(self) -> pd.Series:
        """Only finished days (today doesn't count until it's over)."""
        return self.daily.iloc[:-1] if self.partial_last else self.daily

    @property
    def changes(self) -> pd.Series:
        return self.full.pct_change().dropna()

    @property
    def days(self) -> int:
        return max(0, len(self.full) - 1)

    @property
    def profit(self) -> float:
        return self.daily.iloc[-1] / self.start - 1 if len(self.daily) else 0.0


def _streak(flags) -> int:
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f else 0
        best = max(best, cur)
    return best


def green_streak(f: Facts) -> int:
    return _streak(list(f.changes > 0))


def clean_streak(f: Facts) -> int:
    """Longest run of days without the daily loss limit stopping trading."""
    lim = set(f.limit_days)
    return _streak([d.strftime("%Y-%m-%d") not in lim for d in f.changes.index])


def recovered_after_drop(f: Facts, drop=0.05) -> float:
    """Progress (0-1) toward: fall 5%+ from a high, then make a new high."""
    if len(f.daily) < 2:
        return 0.0
    peak, deep, best = f.daily.iloc[0], 0.0, 0.0
    for v in f.daily:
        if v > peak:
            if deep >= drop:
                return 1.0
            peak, deep = v, 0.0
        deep = max(deep, 1 - v / peak)
        best = max(best, min(deep / drop, 1.0) * 0.5)
    return best


def red_week_then_green_week(f: Facts) -> bool:
    w = f.daily.resample("W").last().pct_change().dropna()
    return any(a < 0 and b > 0 for a, b in zip(w.values, w.values[1:]))


def green_sunday(f: Facts) -> bool:
    c = f.changes
    return bool(((c > 0) & (c.index.dayofweek == 6)).any())


def limit_then_green(f: Facts) -> bool:
    c = f.changes
    for d in f.limit_days:
        nxt = pd.Timestamp(d, tz="UTC") + pd.Timedelta(days=1)
        if nxt in c.index and c.loc[nxt] > 0:
            return True
    return False


def _clip(x):
    return float(max(0.0, min(1.0, x)))


# (id, category, name, description, secret, progress function -> 0..1)
ACHIEVEMENTS = [
    ("p_first_day", "paper", "Fake It Till You Make It",
     "Run paper trading for 1 full day.", False, lambda f: _clip(f.days / 1)),
    ("p_week", "paper", "Paper Trail",
     "Keep paper trading running for 7 days.", False, lambda f: _clip(f.days / 7)),
    ("p_month", "paper", "Long-Con Artist",
     "Keep paper trading running for 30 days.", False, lambda f: _clip(f.days / 30)),
    ("p_streak3", "paper", "Three-Day Getaway",
     "Finish 3 days in a row in profit (paper).", False, lambda f: _clip(green_streak(f) / 3)),
    ("p_clean14", "paper", "Squeaky Clean Record",
     "Go 14 days in a row without the daily loss limit stopping the bot (paper).", False,
     lambda f: _clip(clean_streak(f) / 14)),
    ("p_plus10", "paper", "Monopoly Money Mogul",
     "Grow your paper balance by 10% from where it started.", False, lambda f: _clip(f.profit / 0.10)),
    ("p_comeback", "paper", "Back From the Dead (Account)",
     "After the paper balance falls 5% or more from a high, climb back to a new high.", False,
     recovered_after_drop),
    ("p_secret_sunday", "paper", "Sunday Service",
     "Finish a Sunday (UTC) in profit on paper.", True, lambda f: float(green_sunday(f))),
    ("p_secret_storm", "paper", "Weatherman",
     "Have a losing week on paper, then a winning week right after it.", True,
     lambda f: float(red_week_then_green_week(f))),

    ("r_first_trade", "real", "Going Legit",
     "Place your first real-money trade (testnet doesn't count).", False,
     lambda f: _clip(f.real_trades / 1)),
    ("r_plus1", "real", "First Honest Paycheck",
     "Grow your real balance by 1% from where it started.", False, lambda f: _clip(f.profit / 0.01)),
    ("r_plus5", "real", "Rent Money",
     "Grow your real balance by 5% from where it started.", False, lambda f: _clip(f.profit / 0.05)),
    ("r_streak5", "real", "Getaway Driver",
     "Finish 5 days in a row in profit with real money.", False, lambda f: _clip(green_streak(f) / 5)),
    ("r_cool30", "real", "Ice in the Veins",
     "Trade real money for 30 days without the kill switch ever tripping.", False,
     lambda f: 0.0 if f.kill_trips else _clip(f.days / 30)),
    ("r_clean30", "real", "Model Citizen",
     "Go 30 days in a row without the daily loss limit stopping the bot (real money).", False,
     lambda f: _clip(clean_streak(f) / 30)),
    ("r_secret_lossday", "real", "Took the L, Came Back Swinging",
     "The daily loss limit stopped the bot, and the very next day finished in profit (real money).", True,
     lambda f: float(limit_then_green(f))),
    ("r_secret_bag", "real", "Bag Secured, Hands Clean",
     "Reach +10% on your real balance without the daily loss limit or kill switch ever stopping the bot.",
     True, lambda f: 0.0 if (f.limit_days or f.kill_trips) else _clip(f.profit / 0.10)),
]

GOAL_TYPES = {
    "profit_pct": "Grow the balance by {target}%",
    "green_days": "Have {target} days that finish in profit",
    "balance": "Reach a balance of {target}",
    "green_streak": "Finish {target} days in a row in profit",
}


def goal_progress(goal: dict, f: Facts) -> float:
    t = float(goal["target"])
    if t <= 0:
        return 0.0
    kind = goal["type"]
    if kind == "profit_pct":
        return _clip(100 * f.profit / t)
    if kind == "green_days":
        return _clip(int((f.changes > 0).sum()) / t)
    if kind == "balance":
        cur = f.daily.iloc[-1] if len(f.daily) else f.start
        return _clip((cur - f.start) / (t - f.start)) if t > f.start else 1.0
    if kind == "green_streak":
        return _clip(green_streak(f) / t)
    return 0.0


def load_store(path: Path = ACH_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"unlocked": {}, "goals": []}


def save_store(d: dict, path: Path = ACH_FILE):
    path.write_text(json.dumps(d, indent=1), encoding="utf-8")


def evaluate(facts: dict, path: Path = ACH_FILE, notify=None) -> dict:
    """facts: {"paper": Facts|None, "real": Facts|None}. Returns the list for the
    dashboard and announces newly unlocked achievements once."""
    store = load_store(path)
    out = {"paper": [], "real": [], "goals": []}
    now = pd.Timestamp.now(tz="UTC").isoformat(timespec="minutes")
    for aid, cat, name, desc, secret, fn in ACHIEVEMENTS:
        f = facts.get(cat)
        prog = fn(f) if f is not None and len(f.daily) else 0.0
        unlocked = aid in store["unlocked"] or prog >= 1.0
        if unlocked and aid not in store["unlocked"]:
            store["unlocked"][aid] = now
            if notify:
                notify(f"Achievement unlocked ({cat}): {name} - {desc}")
        hide = secret and not unlocked
        out[cat].append({"id": aid, "name": "???" if hide else name,
                         "description": "Secret achievement. Keep trading smart to find out." if hide else desc,
                         "secret": secret, "progress": 1.0 if unlocked else (0.0 if hide else prog),
                         "unlocked": unlocked, "when": store["unlocked"].get(aid)})
    for g in store.get("goals", []):
        f = facts.get(g.get("category", "paper"))
        prog = goal_progress(g, f) if f is not None and len(f.daily) else 0.0
        out["goals"].append({**g, "progress": prog,
                             "text": GOAL_TYPES.get(g["type"], "").format(target=g["target"])})
    save_store(store, path)
    return out


def facts_from_balances(times, balances, start=None, **kw) -> Facts | None:
    if not len(balances):
        return None
    s = pd.Series(list(balances), index=pd.to_datetime(list(times), utc=True)).sort_index()
    daily = s.resample("1D").last().ffill()
    start = start if start is not None else float(s.iloc[0])
    first = pd.Series([start], index=[daily.index[0] - pd.Timedelta(days=1)])
    today = pd.Timestamp.now(tz="UTC").floor("1D")
    return Facts(pd.concat([first, daily]), start, partial_last=bool(daily.index[-1] >= today), **kw)

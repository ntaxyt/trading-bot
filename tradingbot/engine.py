"""Realistic trading simulator for spot AND leveraged perpetual futures.

How a bar is processed (all prices are real Binance candles):

1. At the bar's OPEN we act on the signal decided at the previous bar's close
   (so the bot never sees the future).
   - If price gapped through our stop loss overnight, we exit at the open.
   - The kill switch / daily loss limit may force us flat instead.
   - Otherwise we enter, exit, flip or resize the position. Every trade pays
     the exchange fee and slippage (we always fill a bit worse than the price).
2. During the bar we check the low/high:
   - Stop loss hit -> we exit at the stop price (minus slippage).
   - Liquidation price hit (futures) -> the exchange closes us and the margin
     is lost. If both could be hit, whichever level is closer to the open
     is assumed to happen first.
3. At the bar's close: futures funding is paid/received, equity is marked,
   and the daily-loss and kill-switch rules are checked (they act at the
   next open).

Position size per trade ("risk-based sizing"):
    size = risk_per_trade / stop_distance      (capped at max_leverage)
so that if the stop is hit, we lose about `risk_per_trade` of the account.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

from .backtest import bar_seconds

try:
    from numba import njit
except ImportError:  # pragma: no cover - works without numba, just slower
    def njit(*a, **k):
        return (lambda f: f) if not (a and callable(a[0])) else a[0]


@dataclass(frozen=True)
class RiskProfile:
    name: str
    market: str = "spot"            # "spot" or "futures" (USDT perpetual)
    allow_short: bool = False
    max_leverage: float = 1.0       # max position value / account value
    risk_per_trade: float = 0.02    # fraction of account lost if the stop is hit
    stop_vol_mult: float = 2.5      # stop distance in multiples of daily volatility
                                    # (0 = no stop loss, size = max_leverage)
    daily_loss_limit: float = 0.05  # stop trading for the day after this loss
    kill_switch_dd: float = 0.25    # stop the bot after this drop from the peak
    kill_cooldown_days: float = 30  # backtest only: restart after this many days
    fee: float = 0.001              # per side
    slippage: float = 0.0005        # per side
    maintenance_margin: float = 0.005
    rebalance_band: float = 0.3     # resize only if size differs by >30%
    daily_profit_target: float = 0.0  # lock in the day once up this much (0 = off)

    def describe(self) -> dict:
        return asdict(self)


PROFILES = {
    "safe": RiskProfile(
        "safe", market="spot", allow_short=False, max_leverage=1.0,
        risk_per_trade=0.02, stop_vol_mult=2.5, daily_loss_limit=0.05,
        kill_switch_dd=0.25, fee=0.001, slippage=0.0005),
    "balanced": RiskProfile(
        "balanced", market="futures", allow_short=True, max_leverage=2.0,
        risk_per_trade=0.02, stop_vol_mult=2.0, daily_loss_limit=0.06,
        kill_switch_dd=0.30, fee=0.0005, slippage=0.0005),
    "aggressive": RiskProfile(
        "aggressive", market="futures", allow_short=True, max_leverage=5.0,
        risk_per_trade=0.05, stop_vol_mult=1.5, daily_loss_limit=0.12,
        kill_switch_dd=0.50, fee=0.0005, slippage=0.0005),
    "extreme": RiskProfile(
        "extreme", market="futures", allow_short=True, max_leverage=10.0,
        risk_per_trade=0.10, stop_vol_mult=1.5, daily_loss_limit=0.20,
        kill_switch_dd=0.60, fee=0.0005, slippage=0.0005),
}


# The four named risk profiles shown in the app. The internal keys stay the same
# so old settings, journals and test results keep working.
PROFILE_LABELS = {"safe": "Conservative", "balanced": "Standard",
                  "aggressive": "Growth", "extreme": "Maximum Growth"}
PROFILE_ALIASES = {"conservative": "safe", "standard": "balanced", "growth": "aggressive",
                   "maximum_growth": "extreme", "maximum": "extreme", "max_growth": "extreme"}
PROFILE_TAGLINES = {
    "safe": "Capital first. Spot only, no leverage, no short selling.",
    "balanced": "Steady. Futures with light leverage and short selling.",
    "aggressive": "Higher return targets with larger swings.",
    "extreme": "Highest risk. Lost 75-90% in historical tests. Not recommended.",
}


def profile_key(name: str) -> str:
    """'Maximum Growth', 'maximum_growth' or 'extreme' -> 'extreme'."""
    k = str(name).strip().lower().replace(" ", "_").replace("-", "_")
    return PROFILE_ALIASES.get(k, k)


def profile_info(key: str, p: RiskProfile | None = None) -> dict:
    """Plain description of one profile, for the dashboard and Telegram.
    Pass p to describe your edited version of the profile."""
    p = p or PROFILES[key]
    return {
        "key": key, "label": PROFILE_LABELS[key], "tagline": PROFILE_TAGLINES[key],
        "risk_per_trade": p.risk_per_trade, "max_leverage": p.max_leverage,
        "stop_vol_mult": p.stop_vol_mult, "daily_loss_limit": p.daily_loss_limit,
        "kill_switch_dd": p.kill_switch_dd, "market": p.market, "allow_short": p.allow_short,
        "lines": {
            "Position size": f"Sized so a stop loss costs about {p.risk_per_trade:.0%} of each coin's share",
            "Stop loss": f"{p.stop_vol_mult:g}x the coin's normal daily move, set on every trade",
            "Leverage": ("None (1x, spot)" if p.max_leverage <= 1 else f"Up to {p.max_leverage:g}x (futures)")
                        + ("" if p.allow_short else ", no short selling"),
            "Daily loss cap": f"Stops for the day at -{p.daily_loss_limit:.0%}",
        },
    }


# Event codes recorded per bar
EV_STOP, EV_LIQ, EV_DAILY, EV_KILL, EV_BUST, EV_TARGET = 1, 2, 4, 8, 16, 32


@njit(cache=True)
def _simulate(o, h, l, c, funding, day, sig, stopdist, fut_a, short_a,
              lev_a, risk_a, dlim_a, kill_a, cooldown_bars, fee_a, slip_a, mmr,
              band, use_controls, target_a):
    # Settings arrive as one value per bar so they can change over time
    # (e.g. you change your daily loss limit while paper trading).
    n = len(o)
    equity = np.empty(n)
    stop_arr = np.zeros(n)    # stop price in force at the close (0 = none)
    liq_arr = np.zeros(n)     # liquidation price at the close (0 = none)
    entry_arr = np.zeros(n)   # average entry price of the open position
    entry = 0.0
    expo = np.zeros(n)        # position value / equity at the close
    events = np.zeros(n, dtype=np.int64)
    cash = 1.0
    q = 0.0                   # signed units held
    stop = 0.0
    stopped_dir = 0
    day_start = 1.0
    cur_day = day[0]
    peak = 1.0
    killed_until = -1
    pending_flat = False
    fees_paid = 0.0
    funding_paid = 0.0
    n_trades = 0
    bust = False
    prev_eq = 1.0
    for i in range(n):
        if bust:
            equity[i] = 0.0
            continue
        p = o[i]
        is_futures = fut_a[i]
        allow_short = short_a[i]
        max_lev = lev_a[i]
        risk = risk_a[i]
        daily_limit = dlim_a[i]
        kill_dd = kill_a[i]
        fee = fee_a[i]
        slip = slip_a[i]
        daily_target = target_a[i]
        if day[i] != cur_day:
            cur_day = day[i]
            day_start = cash + q * p
            if pending_flat and killed_until < i:
                pending_flat = False      # daily halt ends with the day
        # ---- 1. gap through stop at the open
        if q != 0.0 and stop > 0.0 and ((q > 0 and p <= stop) or (q < 0 and p >= stop)):
            px = p * (1 - slip) if q > 0 else p * (1 + slip)
            cash += q * px
            f = abs(q) * px * fee
            cash -= f
            fees_paid += f
            stopped_dir = 1 if q > 0 else -1
            q = 0.0
            n_trades += 1
            events[i] |= EV_STOP
        # ---- decide target
        s = sig[i - 1] if i > 0 else 0.0
        if s != s:  # NaN
            s = 0.0
        d = 1 if s > 0 else (-1 if s < 0 else 0)
        if d < 0 and not allow_short:
            d = 0
        if d != stopped_dir:
            stopped_dir = 0               # signal changed: allowed back in
        if d == stopped_dir and d != 0:
            d = 0                         # wait for a fresh signal after a stop
        if use_controls and (pending_flat or i <= killed_until):
            d = 0
        eq = cash + q * p
        sd = stopdist[i - 1] if i > 0 else 0.0
        if sd < 0:                        # no stop loss: fixed leverage
            target_frac = 0.0 if d == 0 else max_lev * min(abs(s), 1.0)
        elif d == 0 or not (sd > 0):      # no volatility estimate yet
            target_frac = 0.0
        else:
            target_frac = min(risk / sd, max_lev) * min(abs(s), 1.0)
        target_q = d * target_frac * eq / p
        cur_frac = abs(q) * p / eq if eq > 0 else 0.0
        flip = (q > 0 and target_q < 0) or (q < 0 and target_q > 0)
        change = flip or (target_q == 0.0 and q != 0.0) or (q == 0.0 and target_q != 0.0) or \
            abs(target_frac - cur_frac) > band * max(target_frac, cur_frac)
        if change and eq > 0:
            dq = target_q - q
            px = p * (1 + slip) if dq > 0 else p * (1 - slip)
            cash -= dq * px
            f = abs(dq) * px * fee
            cash -= f
            fees_paid += f
            n_trades += 1
            new_dir = (target_q > 0) - (target_q < 0)
            old_dir = (q > 0) - (q < 0)
            q = target_q
            if q != 0.0 and (new_dir != old_dir):
                entry = px
                stop = 0.0
                if sd > 0:
                    stop = px * (1 - sd) if q > 0 else px * (1 + sd)
            if q == 0.0:
                stop = 0.0
        # ---- 2. intrabar stop / liquidation
        if q != 0.0:
            liq = 0.0
            if is_futures:
                if q > 0:
                    liq = -cash / (q * (1 - mmr))
                else:
                    liq = -cash / (q * (1 + mmr))
            if q > 0:
                hit_stop = stop > 0 and l[i] <= stop
                hit_liq = is_futures and liq > 0 and l[i] <= liq
                if hit_liq and (not hit_stop or liq > stop):
                    cash = cash + q * liq - mmr * q * liq
                    q = 0.0
                    events[i] |= EV_LIQ
                    n_trades += 1
                elif hit_stop:
                    px = stop * (1 - slip)
                    cash += q * px
                    f = q * px * fee
                    cash -= f
                    fees_paid += f
                    q = 0.0
                    stopped_dir = 1
                    events[i] |= EV_STOP
                    n_trades += 1
            else:
                hit_stop = stop > 0 and h[i] >= stop
                hit_liq = is_futures and liq > 0 and h[i] >= liq
                if hit_liq and (not hit_stop or liq < stop):
                    cash = cash + q * liq + mmr * q * liq
                    q = 0.0
                    events[i] |= EV_LIQ
                    n_trades += 1
                elif hit_stop:
                    px = stop * (1 + slip)
                    cash += q * px
                    f = -q * px * fee
                    cash -= f
                    fees_paid += f
                    q = 0.0
                    stopped_dir = -1
                    events[i] |= EV_STOP
                    n_trades += 1
        # ---- 3. funding and mark to market
        if is_futures and q != 0.0:
            fpay = q * c[i] * funding[i]
            cash -= fpay
            funding_paid += fpay
        eq = cash + q * c[i]
        if eq <= 0.0:
            equity[i] = 0.0
            events[i] |= EV_BUST
            bust = True
            continue
        equity[i] = eq
        expo[i] = q * c[i] / eq
        if q != 0.0:
            stop_arr[i] = stop
            entry_arr[i] = entry
            if is_futures:
                liq_arr[i] = -cash / (q * (1 - mmr)) if q > 0 else -cash / (q * (1 + mmr))
        if use_controls:
            if i > killed_until and eq > peak:
                peak = eq
            if i > killed_until and eq < peak * (1 - kill_dd):
                killed_until = i + cooldown_bars
                pending_flat = True
                events[i] |= EV_KILL
            elif eq < day_start * (1 - daily_limit) and not pending_flat:
                pending_flat = True
                events[i] |= EV_DAILY
            elif daily_target > 0 and eq >= day_start * (1 + daily_target) and not pending_flat:
                pending_flat = True       # goal reached: bank it, rest until tomorrow
                events[i] |= EV_TARGET
            if i == killed_until:
                peak = eq                 # fresh start after the cooldown
        prev_eq = eq
    return equity, expo, events, fees_paid, funding_paid, n_trades, stop_arr, liq_arr, entry_arr


@dataclass
class SimResult:
    equity: pd.Series
    returns: pd.Series
    exposure: pd.Series
    events: pd.Series
    fees_paid: float
    funding_paid: float
    trades: int
    stop: pd.Series | None = None
    liquidation: pd.Series | None = None
    entry: pd.Series | None = None

    def count(self, code: int) -> int:
        return int(((self.events.values & code) > 0).sum())


def daily_vol(df: pd.DataFrame, days: int = 30) -> pd.Series:
    """Recent volatility of daily-sized moves, known at each bar's close."""
    step = bar_seconds(df.index)
    bpd = 86400 / step
    r = np.log(df["close"]).diff()
    return r.rolling(max(2, int(days * bpd))).std() * np.sqrt(bpd)


FIELDS = ["market", "allow_short", "max_leverage", "risk_per_trade", "daily_loss_limit",
          "kill_switch_dd", "fee", "slippage", "daily_profit_target", "stop_vol_mult"]


def _schedule_arrays(index, profile, schedule):
    """Per-bar setting arrays. `schedule` = [(time, RiskProfile), ...]: each
    profile applies from its time on (before the first: `profile`)."""
    n = len(index)
    seg = np.zeros(n, dtype=np.int64)
    profs = [profile]
    for t, pr in sorted(schedule or [], key=lambda x: x[0]):
        profs.append(pr)
        seg[index >= t] = len(profs) - 1
    out = {}
    for f in FIELDS:
        vals = np.array([(getattr(pr, f) == "futures") if f == "market" else getattr(pr, f)
                         for pr in profs], dtype=float)
        out[f] = vals[seg]
    return out


def simulate(df: pd.DataFrame, signal: pd.Series, profile: RiskProfile,
             use_controls: bool = True, schedule=None) -> SimResult:
    """Run `signal` (target direction/strength in [-1, 1], decided at each
    bar's close) through the account simulator with the given risk profile.
    `schedule` optionally changes settings over time: [(time, RiskProfile)]."""
    sig = signal.reindex(df.index).astype(float).clip(-1, 1).fillna(0.0).values
    arr = _schedule_arrays(df.index, profile, schedule)
    dv = daily_vol(df).values
    stopdist = np.where(arr["stop_vol_mult"] <= 0, -1.0, np.nan_to_num(arr["stop_vol_mult"] * dv, nan=0.0))
    step = bar_seconds(df.index)
    cooldown = int(profile.kill_cooldown_days * 86400 / step)
    funding = df["funding"].values if "funding" in df else np.zeros(len(df))
    day = ((df.index - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(days=1)).values.astype(np.int64)
    eq, expo, ev, fees, fund, nt, stp, liq, ent = _simulate(
        df["open"].values.astype(float), df["high"].values.astype(float),
        df["low"].values.astype(float), df["close"].values.astype(float),
        funding.astype(float), day, sig, stopdist,
        arr["market"] > 0.5, arr["allow_short"] > 0.5, arr["max_leverage"],
        arr["risk_per_trade"], arr["daily_loss_limit"], arr["kill_switch_dd"],
        cooldown, arr["fee"], arr["slippage"], profile.maintenance_margin,
        profile.rebalance_band, use_controls, arr["daily_profit_target"])
    equity = pd.Series(eq, index=df.index)
    prev = equity.shift(1).fillna(1.0)
    rets = (equity / prev.replace(0, np.nan) - 1).fillna(0.0)
    return SimResult(equity, rets, pd.Series(expo, index=df.index),
                     pd.Series(ev, index=df.index), fees, fund, nt,
                     pd.Series(stp, index=df.index), pd.Series(liq, index=df.index),
                     pd.Series(ent, index=df.index))

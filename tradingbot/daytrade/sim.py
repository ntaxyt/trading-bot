"""Fee-realistic day-trading simulator (maker limit orders, day-trading limits).

How an order is filled (target decided at the close of bar t-1, acted on in bar t):
* Entries are post-only LIMIT orders at bar t-1's close. They fill only if
  bar t trades THROUGH the price (low < limit for a buy, high > limit for a
  sell); touching is not enough, since we'd be at the back of the queue. An
  order that doesn't fill within the bar is CANCELLED, not chased. If the
  signal is still there, it is re-posted at most `entry_tries` bars in a row.
* Signal exits also try a maker limit at bar t-1's close; if that doesn't
  fill, the position is closed with a market (taker) order at bar t's close.
* Every trade has a stop loss (`stop_atr` x ATR from entry, at least
  `min_stop`). Stops are market orders: taker fee + slippage, and if the
  bar opens beyond the stop we get the open (gap). If a stop could have been
  hit in the same bar as the entry, we assume it was (worst case).
* Limits: max entries per UTC day, daily loss cap (flat + no new trades until
  the next UTC day), cool-down after `loss_streak` losses in a row, a
  safety time stop, and no re-entry in the same direction after a stop until
  the signal resets.
* Funding (perpetual futures) is paid / earned on positions held through a
  funding time.
Size: risk `risk_per_trade` of the account between entry and stop, capped
at `max_leverage` x the account.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd
from numba import njit

from .strategies import atr


@dataclass(frozen=True)
class Costs:
    # Bybit standard (non-VIP) tier, USDT perpetuals.
    maker_fee: float = 0.0002     # 0.020% per side
    taker_fee: float = 0.00055    # 0.055% per side
    slippage: float = 0.0002      # 0.02% per side on market orders (liquid majors)

    def scaled(self, k: float) -> "Costs":
        return Costs(self.maker_fee * k, self.taker_fee * k, self.slippage * k)


@dataclass(frozen=True)
class Limits:
    risk_per_trade: float = 0.01
    max_leverage: float = 2.0
    stop_atr: float = 2.0
    min_stop: float = 0.0015
    max_trades_day: int = 6
    daily_loss_cap: float = 0.03
    loss_streak: int = 3
    cooldown_h: float = 4.0
    entry_tries: int = 2
    max_hold_h: float = 24.0
    maker: bool = True            # False: every order is a market (taker) order


@dataclass
class DayResult:
    equity: pd.Series
    returns: pd.Series
    leverage: pd.Series
    entries: pd.Series            # 1 where a trade opened
    trades: int
    wins: int
    stops: int
    unfilled: int
    fees: float                   # fees paid, summed as fractions of the account at the time
    funding: float
    halts: int
    cooldowns: int

    @property
    def fill_rate(self) -> float:
        tried = self.trades + self.unfilled
        return self.trades / tried if tried else float("nan")


@njit(cache=True)
def _sim(o, h, l, c, fund, day, sig, dist, fm, ft, slip, risk, maxlev, max_tr,
         dl_cap, streak_n, cool_bars, tries_max, maker, max_hold):
    n = len(c)
    eq = np.ones(n)
    lev = np.zeros(n)
    ent = np.zeros(n)
    bal = 1.0
    d = 0
    qty = entry = stop = 0.0
    entry_fee = 0.0
    held = 0
    cur_day = day[0]
    day_start = 1.0
    trades_today = 0
    halted = False
    cool_until = -1
    streak = 0
    block = 0
    att_dir = 0
    attempts = 0
    n_tr = n_win = n_stop = n_unf = n_halt = n_cool = 0
    fees = 0.0
    funding = 0.0
    for j in range(1, n):
        eq_prev = eq[j - 1]
        if eq_prev <= 0:
            eq[j] = 0.0
            continue
        if day[j] != cur_day:
            cur_day = day[j]
            day_start = eq_prev
            trades_today = 0
            halted = False
        exit_px = -1.0
        exit_fee = 0.0
        stopped = False
        # 1) stop loss first (worst case inside the bar)
        if d == 1 and (o[j] <= stop or l[j] <= stop):
            exit_px = min(o[j], stop) * (1 - slip)
            exit_fee = ft
            stopped = True
        elif d == -1 and (o[j] >= stop or h[j] >= stop):
            exit_px = max(o[j], stop) * (1 + slip)
            exit_fee = ft
            stopped = True
        tgt = sig[j - 1]
        want = 1 if tgt > 0 else (-1 if tgt < 0 else 0)
        if halted or j < cool_until:
            want = 0
        if block != 0 and want != block:
            block = 0
        # 2) signal exit (or reverse)
        if exit_px < 0 and d != 0 and want != d:
            lim = c[j - 1]
            if maker and ((d == 1 and h[j] > lim) or (d == -1 and l[j] < lim)):
                exit_px = lim
                exit_fee = fm
            elif maker:
                exit_px = c[j] * (1 - d * slip)
                exit_fee = ft
            else:
                exit_px = o[j] * (1 - d * slip)
                exit_fee = ft
        if exit_px > 0:
            fee_cash = qty * exit_px * exit_fee
            pnl = d * qty * (exit_px - entry) - fee_cash
            bal += pnl
            fees += fee_cash / eq_prev
            if pnl - entry_fee > 0:
                n_win += 1
                streak = 0
            else:
                streak += 1
                if streak >= streak_n:
                    cool_until = j + cool_bars
                    n_cool += 1
                    streak = 0
            if stopped:
                n_stop += 1
                block = d
            d = 0
            qty = 0.0
        # 3) entry
        if want != att_dir:
            att_dir = want
            attempts = 0
        if (d == 0 and want != 0 and want != block and trades_today < max_tr
                and j >= cool_until and attempts < tries_max and dist[j - 1] > 0):
            attempts += 1
            cap = bal if bal < eq_prev else eq_prev
            notional = cap * min(risk / dist[j - 1], maxlev)
            filled = False
            if maker:
                px = c[j - 1]
                filled = (want == 1 and l[j] < px) or (want == -1 and h[j] > px)
                fee_rate = fm
            else:
                px = o[j] * (1 + want * slip)
                filled = True
                fee_rate = ft
            if filled:
                d = want
                qty = notional / px
                entry = px
                stop = px * (1 - d * dist[j - 1])
                entry_fee = notional * fee_rate
                bal -= entry_fee
                fees += entry_fee / eq_prev
                trades_today += 1
                n_tr += 1
                ent[j] = 1.0
                held = 0
                attempts = 0
                # same-bar stop (worst case)
                if (d == 1 and l[j] <= stop) or (d == -1 and h[j] >= stop):
                    xp = stop * (1 - d * slip)
                    fee_cash = qty * xp * ft
                    bal += d * qty * (xp - entry) - fee_cash
                    fees += fee_cash / eq_prev
                    n_stop += 1
                    block = d
                    streak += 1
                    if streak >= streak_n:
                        cool_until = j + cool_bars
                        n_cool += 1
                        streak = 0
                    d = 0
                    qty = 0.0
            else:
                n_unf += 1
        # 4) funding, mark to market, time stop, daily loss cap
        if d != 0:
            f = d * qty * c[j] * fund[j]
            bal -= f
            funding += f / eq_prev
            held += 1
        e = bal + d * qty * (c[j] - entry)
        force = d != 0 and (held >= max_hold or (not halted and e <= day_start * (1 - dl_cap)))
        if not halted and e <= day_start * (1 - dl_cap):
            halted = True
            n_halt += 1
        if force:
            xp = c[j] * (1 - d * slip)
            fee_cash = qty * xp * ft
            pnl = d * qty * (xp - entry) - fee_cash
            bal += pnl
            fees += fee_cash / eq_prev
            if pnl - entry_fee > 0:
                n_win += 1
                streak = 0
            else:
                streak += 1
            block = d
            d = 0
            qty = 0.0
            e = bal
        if e < 0:
            e = 0.0
        eq[j] = e
        lev[j] = d * qty * c[j] / e if e > 0 else 0.0
    return eq, lev, ent, n_tr, n_win, n_stop, n_unf, fees, funding, n_halt, n_cool


def stop_distance(df: pd.DataFrame, limits: Limits) -> pd.Series:
    return (limits.stop_atr * atr(df) / df["close"]).clip(lower=limits.min_stop)


def simulate_day(df: pd.DataFrame, signal: pd.Series, costs: Costs = Costs(),
                 limits: Limits = Limits(), dist: pd.Series | None = None) -> DayResult:
    from .strategies import bars_per_hour
    bph = bars_per_hour(df.index)
    sig = signal.reindex(df.index).astype(float).fillna(0.0).clip(-1, 1).values
    if dist is None:
        dist = stop_distance(df, limits)
    dist_a = np.nan_to_num(dist.reindex(df.index).values.astype(float), nan=0.0)
    fund = df["funding"].values.astype(float) if "funding" in df else np.zeros(len(df))
    day = ((df.index - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(days=1)).values.astype(np.int64)
    eq, lev, ent, ntr, nwin, nstop, nunf, fees, fund_paid, nhalt, ncool = _sim(
        df["open"].values.astype(float), df["high"].values.astype(float),
        df["low"].values.astype(float), df["close"].values.astype(float),
        fund, day, sig, dist_a, costs.maker_fee, costs.taker_fee, costs.slippage,
        limits.risk_per_trade, limits.max_leverage, limits.max_trades_day,
        limits.daily_loss_cap, limits.loss_streak, int(limits.cooldown_h * bph),
        limits.entry_tries, limits.maker, int(limits.max_hold_h * bph))
    equity = pd.Series(eq, index=df.index)
    rets = equity.pct_change().replace([np.inf, -np.inf], 0.0).fillna(0.0)
    return DayResult(equity, rets, pd.Series(lev, index=df.index), pd.Series(ent, index=df.index),
                     int(ntr), int(nwin), int(nstop), int(nunf), float(fees), float(fund_paid),
                     int(nhalt), int(ncool))


__all__ = ["Costs", "Limits", "DayResult", "simulate_day", "stop_distance", "replace"]

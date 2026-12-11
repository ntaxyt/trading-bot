"""Paper trading: the bot trades with pretend money on live prices.

It uses exactly the same simulator as the backtests, so paper results and
test results are directly comparable. Nothing is sent to any exchange.
State lives in paper/<name>.json; a trade log in paper/<name>_log.csv.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pandas as pd

from .engine import EV_DAILY, EV_KILL, EV_LIQ, EV_STOP, PROFILES, simulate
from .live import current_market, describe_now, ensemble_signal

PAPER_DIR = Path(__file__).resolve().parent.parent / "paper"


def _state_path(name):
    return PAPER_DIR / f"{name}.json"


def start_or_load(name, profile, coins, balance):
    PAPER_DIR.mkdir(exist_ok=True)
    p = _state_path(name)
    if p.exists():
        st = json.loads(p.read_text())
        print(f"Continuing paper account '{name}' started {st['start']} "
              f"({st['profile']}, {', '.join(st['coins'])}, {st['balance']:,.0f} USDT).")
        return st
    st = {"start": pd.Timestamp.now(tz="UTC").floor("4h").isoformat(), "profile": profile,
          "coins": coins, "balance": balance}
    p.write_text(json.dumps(st, indent=1))
    print(f"New paper account '{name}': {balance:,.0f} USDT, profile '{profile}', coins {', '.join(coins)}.")
    return st


def update(name, st, exchange="binance", offline=False):
    prof = PROFILES[st["profile"]]
    start = pd.Timestamp(st["start"])
    per_coin = st["balance"] / len(st["coins"])
    total, rows = 0.0, []
    print("\n" + "=" * 70)
    for coin in st["coins"]:
        sym = coin.upper() + "USDT"
        df = current_market(sym, exchange, offline)
        if offline and start > df.index[-1]:
            start = df.index[-1] - pd.Timedelta(days=30)  # demo: replay last month
        sig, parts = ensemble_signal(df, prof, start)
        sig = sig.where(df.index >= start, 0.0)
        res = simulate(df, sig, prof)
        live = res.equity.index >= start
        eq = res.equity[live] / res.equity[live].iloc[0] * per_coin
        ev = res.events[live]
        total += eq.iloc[-1]
        print(describe_now(sym, df, prof, sig, parts))
        print(f"  Paper account: {eq.iloc[-1]:,.2f} USDT ({eq.iloc[-1] / per_coin - 1:+.2%}), "
              f"position {res.exposure.iloc[-1]:+.2f}x, trades {res.trades}, "
              f"stops {int(((ev & EV_STOP) > 0).sum())}, daily halts {int(((ev & EV_DAILY) > 0).sum())}, "
              f"kill switch {int(((ev & EV_KILL) > 0).sum())}, liquidations {int(((ev & EV_LIQ) > 0).sum())}")
        if res.exposure.iloc[-1] == 0 and sig.iloc[-1] != 0:
            print("  (No position right now: a stop loss or safety limit closed the last trade. "
                  "The bot re-enters when the team signals a fresh trade.)")
        if (ev.iloc[-1] & EV_KILL) or res.events.iloc[-1] & EV_KILL:
            print("  !!! KILL SWITCH TRIPPED: the bot has stopped trading this coin. Review before restarting.")
        rows.append({"time": df.index[-1].isoformat(), "coin": coin, "equity": round(eq.iloc[-1], 2),
                     "position": round(float(res.exposure.iloc[-1]), 3)})
    print(f"\nTOTAL paper balance: {total:,.2f} USDT ({total / st['balance'] - 1:+.2%} since {st['start'][:16]})")
    log = PAPER_DIR / f"{name}_log.csv"
    pd.DataFrame(rows).to_csv(log, mode="a", header=not log.exists(), index=False)
    return total


def run(name="default", profile="safe", coins=("BTC", "ETH"), balance=1000.0,
        exchange="binance", once=False, offline=False):
    st = start_or_load(name, profile, list(coins), balance)
    last_bar = None
    while True:
        bar = pd.Timestamp.now(tz="UTC").floor("4h")
        if bar != last_bar:
            try:
                update(name, st, exchange, offline)
                last_bar = bar
            except Exception as exc:  # network hiccup: try again shortly
                print(f"Update failed ({exc}); retrying in 5 minutes.")
        if once:
            return
        time.sleep(300)

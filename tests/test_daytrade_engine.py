"""V3 day-trading lab: no look-ahead, fee math, simulator limits, walk-forward, gates."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from tradingbot.daytrade import strategies as S
from tradingbot.daytrade.runner import gate_check, run_symbol_tf, stats, summary_md, write_reports
from tradingbot.daytrade.sim import Costs, Limits, simulate_day
from tradingbot.daytrade.walkforward import Candidate, pick, walk_forward


def synth(n=4 * 96 * 6, step="15min", seed=0):
    """Random-walk candles with volume bursts, UTC-indexed."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=n, freq=step, tz="UTC")
    r = rng.normal(0, 0.003, n) + 0.002 * np.sin(np.arange(n) / 40)
    c = 100 * np.exp(np.cumsum(r))
    o = np.r_[c[0], c[:-1]]
    wig = np.abs(rng.normal(0, 0.002, n)) * c
    h = np.maximum(o, c) + wig
    l = np.minimum(o, c) - wig
    v = rng.lognormal(0, 0.6, n) * (1 + 4 * (rng.random(n) < 0.03))
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}, index=idx)


def flat_df(prices, step="15min"):
    idx = pd.date_range("2024-01-01", periods=len(prices), freq=step, tz="UTC")
    p = np.asarray(prices, dtype=float)
    return pd.DataFrame({"open": p, "high": p, "low": p, "close": p, "volume": 1.0}, index=idx)


# ------------------------------------------------------------ no look-ahead

@pytest.mark.parametrize("strat", S.STRATEGIES, ids=lambda s: s.name)
def test_no_lookahead(strat):
    """A signal at bar t must not change when bars after t are removed or altered."""
    df = synth(n=96 * 40)  # 40 days: long enough for the regime filter's warm-up
    cut = len(df) - 300
    for p in strat.grid:
        full = strat.signal(df, p)
        short = strat.signal(df.iloc[:cut], p)
        pd.testing.assert_series_equal(full.iloc[:cut], short, check_names=False)
        # scramble the future: the past signal must not move
        fut = df.copy()
        fut.iloc[cut:, :4] *= 1.5
        pd.testing.assert_series_equal(strat.signal(fut, p).iloc[:cut], full.iloc[:cut], check_names=False)


def test_signals_in_range_and_trade():
    df = synth(n=96 * 40)
    for s in S.STRATEGIES:
        for p in s.grid:
            sig = s.signal(df, p)
            assert sig.between(-1, 1).all()
    assert (S.vwap_snap(df) != 0).any()
    assert (S.session_breakout(df) != 0).any()


def test_session_breakout_flat_after_window():
    df = synth(n=96 * 10)
    sig = S.session_breakout(df, session="london", range_min=60, hold_h=6)
    mins = df.index.hour * 60 + df.index.minute
    outside = (mins < 7 * 60 + 60) | (mins + 15 >= 13 * 60)
    assert (sig[outside] == 0).all()


# ---------------------------------------------------------------- fee math

def test_maker_round_trip_fee_math():
    # Signal long at bar 1's close (price 100). Bar 2 trades through 100 -> fill at 100.
    # Signal flat at bar 3's close (110). Bar 4 trades through 110 -> exit at 110 (maker).
    p = [100, 100, 100, 110, 110, 110]
    df = flat_df(p)
    df.loc[df.index[2], "low"] = 99.0
    df.loc[df.index[4], "high"] = 111.0
    sig = pd.Series([0, 1, 1, 0, 0, 0], index=df.index, dtype=float)
    lim = Limits(risk_per_trade=1.0, max_leverage=1.0, min_stop=0.05, stop_atr=0.0)
    c = Costs(maker_fee=0.001, taker_fee=0.002, slippage=0.0)
    res = simulate_day(df, sig, c, lim)
    # notional = 1.0 (1x), qty = 0.01; entry fee 0.001; gross +0.10; exit fee 0.01*110*0.001
    expected = 1 - 0.001 + 0.10 - 0.0011
    assert res.trades == 1 and res.wins == 1
    assert res.equity.iloc[-1] == pytest.approx(expected, rel=1e-9)
    assert res.fees == pytest.approx(0.001 + 0.0011 / (1 - 0.001 + 0.10), rel=1e-6)


def test_unfilled_limit_is_cancelled_not_chased():
    # Price only goes up: a buy limit at the previous close never trades through.
    df = flat_df(np.linspace(100, 120, 40))
    df["low"] = df["open"]  # low == open == previous close: touch, not through
    sig = pd.Series(1.0, index=df.index)
    res = simulate_day(df, sig, Costs(), Limits(entry_tries=2, min_stop=0.05))
    assert res.trades == 0
    assert res.unfilled == 2  # tried twice, then waits for a fresh signal
    assert res.equity.iloc[-1] == pytest.approx(1.0)


def test_taker_mode_and_doubled_fees_cost_more():
    df = synth(n=96 * 20)
    sig = S.vwap_snap(df, k=2.0, anchor="bb")
    base = simulate_day(df, sig, Costs(), Limits())
    dbl = simulate_day(df, sig, Costs().scaled(2), Limits())
    assert base.trades > 5
    assert dbl.fees > base.fees * 1.8
    assert dbl.equity.iloc[-1] < base.equity.iloc[-1]


def test_stop_loss_taker_with_slippage():
    p = [100, 100, 100, 100, 100]
    df = flat_df(p)
    df.loc[df.index[2], "low"] = 99.5            # fills the buy limit at 100
    df.loc[df.index[3], ["open", "low", "close"]] = [100, 97, 97.5]  # stop at 98 hit
    sig = pd.Series([0, 1, 1, 1, 1], index=df.index, dtype=float)
    c = Costs(maker_fee=0.0, taker_fee=0.001, slippage=0.001)
    lim = Limits(risk_per_trade=0.02, max_leverage=1.0, stop_atr=0.0, min_stop=0.02)
    res = simulate_day(df, sig, c, lim)
    xp = 98 * (1 - 0.001)
    expected = 1 + 0.01 * (xp - 100) - 0.01 * xp * 0.001
    assert res.stops == 1
    assert res.equity.iloc[-1] == pytest.approx(expected, rel=1e-9)


def test_daily_trade_cap_and_loss_streak_cooldown():
    # Alternate signal every bar so it wants to trade constantly; prices zig-zag.
    n = 96 * 3
    p = 100 + np.where(np.arange(n) % 2 == 0, 0.0, 0.3)
    df = flat_df(p)
    df["high"] = df["close"] + 0.5
    df["low"] = df["close"] - 0.5
    sig = pd.Series(np.where(np.arange(n) % 4 < 2, 1.0, -1.0), index=df.index)
    capped = simulate_day(df, sig, Costs(), Limits(max_trades_day=3, loss_streak=99, min_stop=0.05))
    per_day = capped.entries.resample("1D").sum()
    assert per_day.max() <= 3
    cool = simulate_day(df, sig, Costs(), Limits(max_trades_day=99, loss_streak=3, min_stop=0.05))
    assert cool.cooldowns >= 1


def test_daily_loss_cap_halts_until_next_day():
    n = 96 * 2
    p = np.r_[np.full(10, 100.0), np.linspace(100, 90, 40), np.full(n - 50, 90.0)]
    df = flat_df(p)
    df["low"] = df["close"] - 0.01
    df["high"] = df["close"] + 0.01
    sig = pd.Series(1.0, index=df.index)
    res = simulate_day(df, sig, Costs(), Limits(daily_loss_cap=0.01, max_leverage=2,
                                                risk_per_trade=1.0, min_stop=0.5, stop_atr=0))
    assert res.halts >= 1
    day1 = res.leverage[res.leverage.index < df.index[0] + pd.Timedelta(days=1)]
    halt_bar = int(np.argmax(res.equity.values < 0.99))
    assert (day1.iloc[halt_bar + 1:] == 0).all()


def test_perfect_foresight_makes_money_random_loses():
    """Sanity: knowing the next bar must make money; a coin flip must lose about the fees."""
    df = synth(n=96 * 30, seed=3)
    nxt = np.sign(df["close"].shift(-1) - df["close"]).fillna(0)
    good = simulate_day(df, nxt, Costs(), Limits(maker=False))
    assert good.equity.iloc[-1] > 1.5
    rnd = pd.Series(np.random.default_rng(1).choice([-1.0, 1.0], len(df)), index=df.index)
    bad = simulate_day(df, rnd, Costs(), Limits(maker=False))
    assert bad.equity.iloc[-1] < 1.0


# ------------------------------------------------------- walk-forward/gates

def test_pick_sits_out_when_nothing_made_money():
    r = np.full((60, 3), -0.001)
    e = np.full((60, 3), 1.0)
    assert pick(r, e, 10) == -1
    r[:, 1] = 0.002 + np.random.default_rng(0).normal(0, 0.001, 60)
    assert pick(r, e, 10) == 1
    e[:, 1] = 0  # too few trades to judge
    assert pick(r, e, 10) == -1


def test_walk_forward_uses_only_past_choices():
    df = synth(n=96 * 60)
    cands = [Candidate("a", {"k": 1}, pd.Series(1.0, index=df.index)),
             Candidate("b", {"k": 2}, pd.Series(-1.0, index=df.index))]
    for c in cands:
        c.res = simulate_day(df, c.signal)
    oos = df.index[0] + pd.Timedelta(days=30)
    wf = walk_forward(df, cands, "t", oos, train_days=20, test_days=10, min_trades=1)
    assert (wf.signal[wf.signal.index < oos] == 0).all()
    assert len(wf.choices) == 3


def test_gate_logic():
    base = {"BTC": 0.10, "ETH": -0.05, "SOL": 0.20, "BNB": 0.05}
    good = {"BTC": {"per_year": 0.15, "per_year_2x": 0.05}, "ETH": {"per_year": 0.02, "per_year_2x": 0.01},
            "SOL": {"per_year": 0.25, "per_year_2x": 0.10}, "BNB": {"per_year": -0.01, "per_year_2x": -0.03}}
    g = gate_check(good, base)
    assert g["need"] == 3 and g["profitable"] and g["profitable_2x_fees"] and g["beats_swing_bot"] and g["passed"]
    # profitable but dies with doubled fees -> fails
    thin = {k: {"per_year": v["per_year"], "per_year_2x": -0.01} for k, v in good.items()}
    assert not gate_check(thin, base)["passed"]
    # profitable everywhere but worse than the swing bot on 2 coins -> fails gate 3
    slow = {k: {"per_year": 0.01, "per_year_2x": 0.005} for k in good}
    g = gate_check(slow, base)
    assert g["profitable"] and not g["beats_swing_bot"] and not g["passed"]
    assert g["coins_beating_swing"] == ["ETH"]


def test_stats_basic():
    idx = pd.date_range("2023-01-01", periods=366, freq="1D", tz="UTC")
    eq = pd.Series(np.linspace(1, 1.1, 366), index=idx)
    st = stats(eq, idx[0])
    assert st["per_year"] == pytest.approx(0.1, abs=0.002)
    assert st["max_drop"] == 0


def test_end_to_end_report(tmp_path):
    df = synth(n=96 * 50, seed=5)
    rows = run_symbol_tf("TESTUSDT", "15m", Costs(), Limits(), log=lambda *_: None,
                         oos_start=df.index[0] + pd.Timedelta(days=35), df=df)
    assert {r["strategy"] for r in rows} == {s.name for s in S.STRATEGIES} | {"auto"}
    gates = {f"{r['strategy']}@15m": gate_check({"TEST": r}, {"TEST": 0.0}) for r in rows}
    for r in rows:
        r["passes_gates"] = gates[f"{r['strategy']}@15m"]["passed"]
    out = {"generated": "now", "test_window": {"from": "x"}, "rows": rows, "baseline": {},
           "gates": gates, "any_passed": False}
    j, m = write_reports(out, tmp_path)
    assert j.exists() and "Gate scorecard" in m.read_text()
    assert "| Strategy | TF | Coin |" in summary_md(out)
    assert not math.isnan(rows[0]["fees_pct"])

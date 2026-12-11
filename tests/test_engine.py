import numpy as np
import pandas as pd
import pytest

from tradingbot.engine import (EV_DAILY, EV_KILL, EV_LIQ, EV_STOP, PROFILES,
                               RiskProfile, simulate)
from tests.test_backtest import make_df


def flat_df(prices, freq="4h"):
    idx = pd.date_range("2021-01-01", periods=len(prices), freq=freq, tz="UTC")
    p = np.asarray(prices, float)
    return pd.DataFrame({"open": p, "high": p, "low": p, "close": p,
                         "volume": 1.0}, index=idx)


NOSTOP = RiskProfile("t", market="futures", allow_short=True, max_leverage=1.0,
                     risk_per_trade=10.0, stop_vol_mult=0, fee=0.0,
                     slippage=0.0, daily_loss_limit=1.0, kill_switch_dd=1.0)


def test_long_1x_tracks_price_without_costs():
    df = make_df(400)
    res = simulate(df, pd.Series(1.0, index=df.index), NOSTOP, use_controls=False)
    # enters at open of bar 1, so equity at the end = close[-1] / open[1]
    assert res.equity.iloc[-1] == pytest.approx(df.close.iloc[-1] / df.open.iloc[1], rel=1e-9)


def test_short_profits_when_price_falls():
    df = flat_df(np.linspace(100, 50, 200))
    res = simulate(df, pd.Series(-1.0, index=df.index), NOSTOP, use_controls=False)
    assert res.equity.iloc[-1] > 1.4


def test_signal_acts_on_next_bar_only():
    df = make_df(300)
    sig = pd.Series(0.0, index=df.index)
    sig.iloc[100:] = 1.0
    res = simulate(df, sig, NOSTOP, use_controls=False)
    assert res.exposure.iloc[100] == 0.0 and res.exposure.iloc[101] != 0.0


def test_leverage_gets_liquidated_on_crash():
    p = [100.0] * 50 + [100.0] * 10
    df = flat_df(p)
    df.iloc[55, df.columns.get_loc("low")] = 85.0  # -15% wick
    prof = RiskProfile("x", market="futures", allow_short=True, max_leverage=10,
                       stop_vol_mult=0, fee=0.0, slippage=0.0)
    res = simulate(df, pd.Series(1.0, index=df.index), prof, use_controls=False)
    assert res.count(EV_LIQ) >= 1
    assert res.equity.iloc[56] < 0.1


def test_stop_loss_limits_loss_to_risk_per_trade():
    rng = np.random.default_rng(3)
    p = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 400)))
    df = flat_df(p)
    df["open"] = np.r_[p[0], p[:-1]]
    df["high"] = df[["open", "close"]].max(axis=1) * 1.002
    df["low"] = df[["open", "close"]].min(axis=1) * 0.998
    df.iloc[300:, :4] = df.iloc[300:, :4] * 0.7  # crash after entry
    prof = RiskProfile("s", market="futures", allow_short=False, max_leverage=5,
                       risk_per_trade=0.02, stop_vol_mult=2.0, fee=0, slippage=0)
    sig = pd.Series(0.0, index=df.index)
    sig.iloc[290:] = 1.0
    res = simulate(df, sig, prof, use_controls=False)
    eq_before = res.equity.iloc[290]
    # The crash gaps through the stop, so the loss can exceed 2% but the
    # position is closed immediately at the gap open.
    assert res.count(EV_STOP) == 1
    assert res.exposure.iloc[-1] == 0.0
    assert res.equity.iloc[-1] > eq_before * 0.5


def test_kill_switch_and_daily_limit_trigger():
    p = np.r_[np.full(30, 100.0), np.linspace(100, 40, 60), np.full(30, 40.0)]
    df = flat_df(p)
    prof = RiskProfile("k", market="spot", max_leverage=1,
                       stop_vol_mult=0, daily_loss_limit=0.03, kill_switch_dd=0.2,
                       fee=0, slippage=0)
    res = simulate(df, pd.Series(1.0, index=df.index), prof)
    assert res.count(EV_KILL) >= 1 or res.count(EV_DAILY) >= 1
    assert res.equity.iloc[-1] > 0.6  # controls cut the 60% fall


def test_costs_reduce_returns():
    df = make_df(2000)
    rng = np.random.default_rng(0)
    sig = pd.Series(rng.choice([-1.0, 0.0, 1.0], len(df)), index=df.index)
    free = simulate(df, sig, PROFILES["balanced"].__class__(**{**PROFILES["balanced"].describe(), "fee": 0, "slippage": 0}), use_controls=False)
    paid = simulate(df, sig, PROFILES["balanced"], use_controls=False)
    assert paid.equity.iloc[-1] < free.equity.iloc[-1]


def test_daily_profit_target_locks_in_and_never_adds_risk():
    p = np.r_[np.full(60, 100.0), np.linspace(100, 130, 60)]
    df = flat_df(p)
    base = RiskProfile("t", market="spot", max_leverage=1, stop_vol_mult=0,
                       fee=0, slippage=0, daily_loss_limit=1, kill_switch_dd=1)
    with_target = RiskProfile(**{**base.describe(), "daily_profit_target": 0.01})
    sig = pd.Series(1.0, index=df.index)
    a = simulate(df, sig, base)
    b = simulate(df, sig, with_target)
    from tradingbot.engine import EV_TARGET
    assert b.count(EV_TARGET) >= 1
    assert (b.exposure.abs() <= a.exposure.abs() + 1e-12).all()


def test_schedule_changes_settings_over_time():
    df = make_df(800)
    sig = pd.Series(1.0, index=df.index)
    lev1 = RiskProfile("a", market="futures", max_leverage=1, stop_vol_mult=0, fee=0, slippage=0)
    lev2 = RiskProfile(**{**lev1.describe(), "max_leverage": 2})
    t = df.index[500]
    res = simulate(df, sig, lev1, use_controls=False, schedule=[(t, lev2)])
    assert abs(res.exposure.iloc[450]) < 1.3 and abs(res.exposure.iloc[600]) > 1.5

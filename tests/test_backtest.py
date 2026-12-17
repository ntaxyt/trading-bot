import numpy as np
import pandas as pd
import pytest

from tradingbot.backtest import Costs, run_backtest
from tradingbot.strategies import SHORT_TERM, STRATEGIES


def make_df(n=3000, seed=0, freq="4h"):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    open_ = np.r_[close[0], close[:-1]]
    hi = np.maximum(open_, close) * 1.01
    lo = np.minimum(open_, close) * 0.99
    idx = pd.date_range("2020-01-01", periods=n, freq=freq, tz="UTC")
    return pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close,
                         "volume": 1.0}, index=idx)


@pytest.mark.parametrize("strat", STRATEGIES + SHORT_TERM, ids=lambda s: s.name)
def test_no_lookahead(strat):
    """A signal at bar t must not change when future bars are added."""
    df = make_df()
    cut = 2000
    for p in list(strat.param_sets())[:6] or [{}]:
        full = strat.signal(df, p)
        if full is None:
            continue
        part = strat.signal(df.iloc[:cut], p)
        pd.testing.assert_series_equal(full.iloc[:cut].fillna(-1), part.fillna(-1),
                                       check_names=False)


def test_trades_at_next_open_and_pays_costs():
    df = make_df(10)
    target = pd.Series(0.0, index=df.index)
    target.iloc[3:] = 1.0  # decide at close of bar 3
    bt = run_backtest(df, target, Costs(fee=0.001, slippage=0.0))
    assert bt.position.iloc[3] == 0.0 and bt.position.iloc[4] == 1.0
    # First held bar pays one fee.
    expected = df["open"].iloc[5] / df["open"].iloc[4] - 1 - 0.001
    assert bt.returns.iloc[4] == pytest.approx(expected)
    assert bt.trades == 1


def test_buy_hold_matches_price_minus_entry_fee():
    df = make_df(500)
    bt = run_backtest(df, pd.Series(1.0, index=df.index), Costs(0.001, 0.0))
    o = df["open"]
    r1 = o.iloc[2] / o.iloc[1] - 1  # first held bar pays the entry fee
    expected = (o.iloc[-1] / o.iloc[1]) * (1 + r1 - 0.001) / (1 + r1)
    assert bt.equity.iloc[-1] == pytest.approx(expected, rel=1e-9)


def test_random_signals_lose_money_after_costs():
    """Sanity: coin-flip trading on random-walk prices must not look profitable."""
    df = make_df(5000, seed=1)
    rng = np.random.default_rng(2)
    sig = pd.Series(rng.integers(0, 2, len(df)).astype(float), index=df.index)
    bt = run_backtest(df, sig)
    gross = run_backtest(df, sig, Costs(0, 0))
    assert bt.equity.iloc[-1] < gross.equity.iloc[-1]

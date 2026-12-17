import numpy as np
import pandas as pd

from tradingbot.basket import Basket, eligibility, xs_momentum_signals
from tests.test_backtest import make_df


def coins(n=5, bars=3000):
    out = {}
    for i in range(n):
        df = make_df(bars, seed=i)
        df["volume"] = 1e6 * (1 + i)  # dollar volume ~1e8+ per bar
        out[f"C{i}USDT"] = df
    return out


def test_eligibility_needs_listing_age_and_volume():
    df = make_df(1000)
    df["volume"] = 1.0  # ~$100 a bar: far below the volume filter
    assert not eligibility(df).any()
    df["volume"] = 1e6
    e = eligibility(df)
    assert not e.iloc[:360].any() and e.iloc[400:].all()


def test_xs_momentum_has_no_lookahead():
    c = coins()
    b = Basket(c)
    full = xs_momentum_signals(c, b.elig, 7, 2)
    cut = 2200
    c2 = {s: df.iloc[:cut] for s, df in c.items()}
    b2 = Basket(c2)
    part = xs_momentum_signals(c2, b2.elig, 7, 2)
    for s in c:
        pd.testing.assert_series_equal(full[s].iloc[:cut], part[s], check_names=False)


def test_coin_weight_is_capped():
    b = Basket(coins(3))
    assert b.weights.max().max() <= 0.2 + 1e-12

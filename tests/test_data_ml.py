import numpy as np
import pandas as pd

from tradingbot.data import attach_funding
from tradingbot.ml import ml_probability
from tests.test_backtest import make_df


def test_funding_goes_to_bar_that_held_through_it():
    df = make_df(12)  # 4h bars from 2020-01-01 00:00
    f = pd.DataFrame({"funding_rate": [0.001, 0.002]},
                     index=pd.to_datetime(["2020-01-01 08:00", "2020-01-01 10:00"], utc=True))
    out = attach_funding(df, f)
    # 08:00 stamp belongs to the 04:00-08:00 bar; 10:00 to the 08:00-12:00 bar
    assert out["funding"].iloc[1] == 0.001
    assert out["funding"].iloc[2] == 0.002


def test_ml_has_no_lookahead():
    df = make_df(6000, seed=5)
    df["volume"] = np.random.default_rng(1).lognormal(0, 0.5, len(df))
    start = df.index[4000]
    full = ml_probability(df, start, min_train_days=300)
    cut = 4600
    part = ml_probability(df.iloc[:cut], start, min_train_days=300)
    a, b = full.iloc[:cut], part
    m = a.notna() & b.notna()
    assert m.sum() > 100
    np.testing.assert_allclose(a[m].values, b[m].values)

"""Machine-learning signal: gradient-boosted trees that read ~20 market
features (multi-timeframe momentum, trend distance, volatility, volume,
RSI, range position, efficiency ratio, funding) and estimate the chance
that price is higher one day later.

Strict walk-forward training: the model used on any date was trained only on
data that was fully known before that date (labels that peek past the cut are
dropped, a "purge"). Hyper-parameters are fixed in advance and never tuned on
results, so the backtest can't be flattered by searching settings.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .indicators import (channel_position, daily_volatility, efficiency_ratio,
                         momentum, n_bars, rsi, sma, volume_z)


def features(df: pd.DataFrame) -> pd.DataFrame:
    f = pd.DataFrame(index=df.index)
    vol = daily_volatility(df, 30)
    for d in (0.5, 1, 3, 7, 14, 30, 90):
        f[f"mom_{d}d"] = momentum(df, d) / vol  # in units of daily vol
    for d in (20, 50, 200):
        f[f"dist_sma{d}"] = (df["close"] / sma(df, d) - 1) / vol
    f["vol_30d"] = vol
    f["vol_ratio"] = daily_volatility(df, 7) / vol
    f["rsi_short"] = rsi(df["close"], n_bars(df, 2))
    f["rsi_14d"] = rsi(df["close"], n_bars(df, 14))
    f["chan_20d"] = channel_position(df, 20)
    f["chan_90d"] = channel_position(df, 90)
    f["er_10d"] = efficiency_ratio(df, 10)
    f["er_30d"] = efficiency_ratio(df, 30)
    f["volume_z"] = volume_z(df, 30)
    f["range_rel"] = (df["high"] - df["low"]) / df["close"] / vol
    if "funding" in df:
        f["funding_3d"] = df["funding"].rolling(n_bars(df, 3)).sum()
    hour = df.index.hour
    f["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    f["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    return f.replace([np.inf, -np.inf], np.nan)


def ml_probability(df: pd.DataFrame, start: pd.Timestamp, horizon_days: float = 3.0,
                   retrain_days: int = 90, min_train_days: int = 540,
                   seed: int = 0) -> pd.Series:
    """Out-of-sample P(price higher in `horizon_days`), NaN before `start`."""
    from sklearn.ensemble import HistGradientBoostingClassifier

    X = features(df)
    h = n_bars(df, horizon_days)
    # Label: did price rise from the next open to the open h bars later?
    fwd = df["open"].shift(-1 - h) / df["open"].shift(-1) - 1
    y = (fwd > 0).astype(float).where(fwd.notna())
    # The label of bar t is only known at bar t+1+h.
    label_known = pd.Series(df.index, index=df.index).shift(-1 - h)

    out = pd.Series(np.nan, index=df.index)
    t = max(start, df.index[0] + pd.Timedelta(days=min_train_days))
    while t <= df.index[-1]:
        t_end = t + pd.Timedelta(days=retrain_days)
        train = (label_known < t) & y.notna() & X.notna().all(axis=1)
        # Use the most recent 4 years: markets change.
        train &= df.index >= t - pd.Timedelta(days=4 * 365)
        if train.sum() > 1000:
            model = HistGradientBoostingClassifier(
                max_depth=3, learning_rate=0.05, max_iter=150,
                min_samples_leaf=200, l2_regularization=1.0, random_state=seed)
            model.fit(X[train].values, y[train].values)
            test = (df.index >= t) & (df.index < t_end)
            Xt = X[test]
            ok = Xt.notna().all(axis=1).values
            p = np.full(len(Xt), 0.5)
            if ok.any():
                p[ok] = model.predict_proba(Xt.values[ok])[:, 1]
            out[test] = p
        t = t_end
    return out


def ml_signal(df: pd.DataFrame, start: pd.Timestamp, threshold: float = 0.05,
              smooth_days: float = 1.0, **kw) -> pd.Series:
    """Trade the ML probability with smoothing and hysteresis so it doesn't
    flip-flop (an earlier version traded ~600 times a year and fees ate a
    real but small edge). Long when smoothed P(up) > 0.5 + threshold, hold
    until it drops below 0.5; short is the mirror image."""
    p = ml_probability(df, start, **kw)
    ps = p.rolling(n_bars(df, smooth_days), min_periods=1).mean()
    v = ps.values
    pos = np.zeros(len(v))
    st = 0.0
    for i in range(len(v)):
        x = v[i]
        if x != x:
            st = 0.0
        elif x > 0.5 + threshold:
            st = 1.0
        elif x < 0.5 - threshold:
            st = -1.0
        elif (st > 0 and x < 0.5) or (st < 0 and x > 0.5):
            st = 0.0
        pos[i] = st
    return pd.Series(pos, index=df.index)

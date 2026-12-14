"""V2 AI day-trading lab: 15-minute candles, a machine-learning model, an honest backtest.

Honesty rules (same as V1):
* Features at bar t use only data up to the close of bar t. A trade is filled at the NEXT bar's open.
* The model is retrained every `retrain_days` on PAST data only, and labels that reach into the
  future are cut off (purge), so the model never sees an answer it could not have known.
* All settings below are fixed IN ADVANCE. They are never tuned on the test results.
* Fees and slippage are charged on every change of position. Funding is charged while a position is held.
* The model only "passes" if it earns money out of sample AFTER double fees, and beats doing nothing smart.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

BARS_PER_DAY = 96  # 15-minute bars


@dataclass
class Config:
    horizon: int = 16          # look 16 bars (4 hours) ahead
    threshold: float = 0.56    # trade only when the model is at least this sure (either direction)
    retrain_days: int = 30
    min_train_days: int = 180
    fee: float = 0.0005        # 0.05% per side (futures taker)
    slippage: float = 0.0005   # 0.05% per side
    target_daily_vol: float = 0.02  # size positions so a normal day moves the account ~2%
    max_size: float = 2.0
    min_hold: int = 16         # once in a trade, stay at least this many bars (cuts fee drain)
    seed: int = 0

    @property
    def per_side(self) -> float:
        return self.fee + self.slippage


FEATURE_TEXT = {
    "r1": "last 15 minutes' move", "r4": "last hour's move", "r16": "last 4 hours' move", "r96": "last day's move",
    "r384": "last 4 days' move", "dist96": "price vs. 1-day average", "dist384": "price vs. 4-day average",
    "vol_ratio": "volatility now vs. normal", "rsi14": "RSI (overbought/oversold)", "rsi96": "slow RSI",
    "chan96": "position inside 1-day range", "vol_z": "trading volume vs. normal", "range_z": "candle size vs. normal",
    "hour_sin": "time of day", "hour_cos": "time of day (2)", "btc_r4": "Bitcoin's last hour", "btc_r16": "Bitcoin's last 4 hours",
    "efficiency": "how straight the trend is",
}


def _rsi(c: pd.Series, n: int) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def features(df: pd.DataFrame, btc: pd.DataFrame | None = None) -> pd.DataFrame:
    c = df["close"]
    ret = np.log(c).diff()
    vol = ret.rolling(BARS_PER_DAY * 3).std().replace(0, np.nan)  # per-bar vol, 3 days
    f = pd.DataFrame(index=df.index)
    for n in (1, 4, 16, 96, 384):
        f[f"r{n}"] = np.log(c).diff(n) / (vol * np.sqrt(n))
    for n in (96, 384):
        f[f"dist{n}"] = (c / c.rolling(n).mean() - 1) / (vol * np.sqrt(n))
    f["vol_ratio"] = ret.rolling(16).std() / vol
    f["rsi14"] = _rsi(c, 14)
    f["rsi96"] = _rsi(c, 96)
    hi, lo = df["high"].rolling(96).max(), df["low"].rolling(96).min()
    f["chan96"] = (c - lo) / (hi - lo).replace(0, np.nan)
    v = np.log1p(df["volume"])
    f["vol_z"] = (v - v.rolling(BARS_PER_DAY * 7).mean()) / v.rolling(BARS_PER_DAY * 7).std()
    rng = (df["high"] - df["low"]) / c
    f["range_z"] = (rng - rng.rolling(BARS_PER_DAY * 3).mean()) / rng.rolling(BARS_PER_DAY * 3).std()
    f["efficiency"] = (c.diff(96).abs() / c.diff().abs().rolling(96).sum().replace(0, np.nan))
    h = df.index.hour + df.index.minute / 60
    f["hour_sin"], f["hour_cos"] = np.sin(2 * np.pi * h / 24), np.cos(2 * np.pi * h / 24)
    if btc is not None:
        bc = np.log(btc["close"]).reindex(df.index)
        bvol = bc.diff().rolling(BARS_PER_DAY * 3).std()
        f["btc_r4"] = bc.diff(4) / (bvol * 2)
        f["btc_r16"] = bc.diff(16) / (bvol * 4)
    return f.replace([np.inf, -np.inf], np.nan)


def make_model(seed: int = 0):
    from sklearn.ensemble import HistGradientBoostingClassifier
    # Small, slow-learning trees on purpose: crypto noise is huge and big models just memorise it.
    return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.04, max_iter=120, min_samples_leaf=400,
                                          l2_regularization=5.0, random_state=seed)


def walk_forward_probability(df: pd.DataFrame, btc: pd.DataFrame | None, cfg: Config = Config()) -> pd.Series:
    """P(price is higher in `horizon` bars), predicted out of sample. NaN before the first model exists."""
    X = features(df, btc)
    h = cfg.horizon
    fwd = df["open"].shift(-1 - h) / df["open"].shift(-1) - 1
    y = (fwd > 0).astype(float).where(fwd.notna())
    known_at = pd.Series(df.index, index=df.index).shift(-1 - h)  # when each label becomes known
    out = pd.Series(np.nan, index=df.index)
    t = df.index[0] + pd.Timedelta(days=cfg.min_train_days)
    while t < df.index[-1]:
        end = t + pd.Timedelta(days=cfg.retrain_days)
        ok = (known_at <= t) & y.notna() & X.notna().all(axis=1)  # purge: only labels known BEFORE t
        if ok.sum() > 5000:
            m = make_model(cfg.seed).fit(X[ok], y[ok])
            mask = (df.index >= t) & (df.index < end) & X.notna().all(axis=1).values
            if mask.any():
                out[mask] = m.predict_proba(X[mask])[:, 1]
        t = end
    return out


def target_position(prob: pd.Series, df: pd.DataFrame, cfg: Config = Config()) -> pd.Series:
    """+size long, -size short, 0 flat. Bigger when the model is surer, smaller when the market is wild."""
    ret = np.log(df["close"]).diff()
    daily_vol = ret.rolling(BARS_PER_DAY * 3).std() * np.sqrt(BARS_PER_DAY)
    size = (cfg.target_daily_vol / daily_vol).clip(upper=cfg.max_size).fillna(0.0)
    conf = ((prob - 0.5).abs() / (cfg.threshold - 0.5)).clip(upper=1.5)
    d = np.where(prob >= cfg.threshold, 1.0, np.where(prob <= 1 - cfg.threshold, -1.0, 0.0))
    raw = pd.Series(d, index=df.index) * size * conf.clip(lower=1.0) / 1.0
    # minimum hold: don't change the position again until `min_hold` bars passed since the last change
    arr, out, last, cur = raw.fillna(0).values, np.zeros(len(raw)), -10**9, 0.0
    for i, v in enumerate(arr):
        if i - last >= cfg.min_hold and (np.sign(v) != np.sign(cur) or (v == 0) != (cur == 0)):
            cur, last = v, i
        elif np.sign(v) == np.sign(cur) and cur != 0:
            cur = v if abs(v - cur) > 0.25 * abs(cur) else cur  # resize only on big changes
        out[i] = cur
    return pd.Series(out, index=df.index)


@dataclass
class Result:
    equity: pd.Series
    returns: pd.Series
    position: pd.Series
    trades: int
    stats: dict = field(default_factory=dict)


def backtest(df: pd.DataFrame, target: pd.Series, cfg: Config = Config(), cost_mult: float = 1.0,
             funding_per_bar: float = 0.0001 / 32) -> Result:
    held = target.shift(1).fillna(0.0)               # decided at close, filled at next open
    bar_ret = (df["open"].shift(-1) / df["open"] - 1.0).fillna(0.0)
    turnover = held.diff().abs().fillna(held.abs())
    net = held * bar_ret - turnover * cfg.per_side * cost_mult - held.clip(lower=0) * funding_per_bar + held.clip(upper=0) * funding_per_bar
    eq = (1 + net).cumprod()
    return Result(eq, net, held, int((turnover > 1e-9).sum()))


def stats(res: Result, start: pd.Timestamp | None = None) -> dict:
    r = res.returns if start is None else res.returns[res.returns.index >= start]
    if len(r) < 10:
        return {}
    eq = (1 + r).cumprod()
    yrs = len(r) / (BARS_PER_DAY * 365.25)
    sd = r.std()
    held = res.position.reindex(r.index)
    return {"sharpe": float(r.mean() / sd * np.sqrt(BARS_PER_DAY * 365.25)) if sd > 0 else 0.0,
            "per_year": float(eq.iloc[-1] ** (1 / yrs) - 1), "total": float(eq.iloc[-1] - 1),
            "max_drawdown": float((eq / eq.cummax() - 1).min()), "years": round(yrs, 2),
            "time_in_market": float((held.abs() > 0).mean()),
            "trades": int(((held.diff().abs().fillna(0)) > 1e-9).sum())}


def explain(model, x_row: pd.Series, X_ref: pd.DataFrame, top: int = 5) -> list[dict]:
    """Plain-English 'what the model sees right now': features furthest from normal, with how the
    model's answer changes if that feature were typical (a simple, model-agnostic what-if)."""
    base = float(model.predict_proba(x_row.to_frame().T)[0, 1])
    med = X_ref.median()
    rows = []
    for k in x_row.index:
        alt = x_row.copy()
        alt[k] = med[k]
        delta = base - float(model.predict_proba(alt.to_frame().T)[0, 1])
        rows.append({"feature": k, "label": FEATURE_TEXT.get(k, k), "value": float(x_row[k]), "push": delta})
    rows.sort(key=lambda r: -abs(r["push"]))
    return rows[:top]

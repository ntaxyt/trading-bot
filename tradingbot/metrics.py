"""Performance statistics."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .backtest import periods_per_year


def summarize(returns: pd.Series, position: pd.Series | None = None) -> dict:
    returns = returns.dropna()
    if len(returns) < 2:
        return {}
    ppy = periods_per_year(returns.index)
    equity = (1 + returns).cumprod()
    years = len(returns) / ppy
    total = equity.iloc[-1] - 1
    cagr = equity.iloc[-1] ** (1 / years) - 1 if equity.iloc[-1] > 0 else -1.0
    vol = returns.std() * np.sqrt(ppy)
    sharpe = returns.mean() / returns.std() * np.sqrt(ppy) if returns.std() > 0 else 0.0
    downside = returns[returns < 0].std() * np.sqrt(ppy)
    sortino = returns.mean() * ppy / downside if downside > 0 else 0.0
    dd = equity / equity.cummax() - 1
    mdd = dd.min()
    out = {
        "total_return": total,
        "cagr": cagr,
        "volatility": vol,
        "sharpe": sharpe,
        "sortino": sortino,
        "max_drawdown": mdd,
        "calmar": cagr / abs(mdd) if mdd < 0 else np.nan,
        "years": years,
    }
    daily = (1 + returns).resample("1D").prod() - 1
    out["worst_day"] = float(daily.min())
    out["bad_day_1in100"] = float(daily.quantile(0.01))  # 1 day in 100 is this bad or worse
    if position is not None:
        out["exposure"] = float((position.reindex(returns.index) > 0).mean())
    return out

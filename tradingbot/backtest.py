"""Bar-by-bar backtester for long/flat (spot) strategies.

Rules that keep results honest:
* A strategy returns a TARGET POSITION per bar (0 = all cash, 1 = all in),
  computed only from data up to and including that bar's close.
* That target is executed at the NEXT bar's open. So a signal can never
  trade on the price that produced it (no lookahead).
* Every change in position pays exchange fee + slippage on the traded amount.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class Costs:
    fee: float = 0.001        # 0.10% per side: Binance spot taker fee, no discounts
    slippage: float = 0.0005  # 0.05% per side: price moves against us when we fill

    @property
    def per_side(self) -> float:
        return self.fee + self.slippage


@dataclass
class BacktestResult:
    equity: pd.Series       # portfolio value, starting at 1.0
    returns: pd.Series      # net per-bar returns
    position: pd.Series     # position actually held during each bar
    costs_paid: float       # total costs as fraction of starting capital (approx.)
    trades: int


def run_backtest(df: pd.DataFrame, target: pd.Series, costs: Costs = Costs()) -> BacktestResult:
    target = target.reindex(df.index).astype(float).clip(0.0, 1.0).fillna(0.0)
    # Executed at next open -> held from open[t+1] to open[t+2].
    held = target.shift(1).fillna(0.0)
    # Open-to-open return of the bar we hold through.
    open_ = df["open"]
    bar_ret = (open_.shift(-1) / open_ - 1.0).fillna(0.0)
    turnover = held.diff().abs().fillna(held.abs())
    # Drift-free approximation: costs charged on the traded fraction of equity.
    net = held * bar_ret - turnover * costs.per_side
    equity = (1.0 + net).cumprod()
    cost_series = turnover * costs.per_side * equity.shift(1).fillna(1.0)
    trades = int((turnover > 1e-9).sum())
    return BacktestResult(equity=equity, returns=net, position=held,
                          costs_paid=float(cost_series.sum()), trades=trades)


def bar_seconds(index: pd.DatetimeIndex) -> float:
    """Typical candle length in seconds (works for any datetime resolution)."""
    return pd.Series(index).diff().median().total_seconds()


def periods_per_year(index: pd.DatetimeIndex) -> float:
    step = bar_seconds(index)
    return 365.25 * 24 * 3600 / step

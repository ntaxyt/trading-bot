"""Walk-forward (out-of-sample) testing.

Repeat: pick the best settings using only the past `train_days`, then trade
the next `test_days` with those settings frozen. Gluing the test windows
together gives a track record made only of periods the strategy had never
seen while being tuned, which is the honest estimate of future performance.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .backtest import Costs, run_backtest
from .metrics import summarize
from .strategies import Strategy


@dataclass
class WalkForwardResult:
    strategy: str
    oos_returns: pd.Series
    oos_position: pd.Series
    chosen: list = field(default_factory=list)  # (test_start, params)
    n_param_sets: int = 0


def _score(ret: pd.Series) -> float:
    s = summarize(ret)
    return s.get("sharpe", -np.inf) if s else -np.inf


def walk_forward(df: pd.DataFrame, strat: Strategy, costs: Costs = Costs(),
                 train_days: int = 730, test_days: int = 180,
                 warmup_days: int = 250) -> WalkForwardResult:
    # Signals are computed once on the full history. That is safe because every
    # strategy only looks backwards (tests/test_no_lookahead.py checks this);
    # it also gives each window a proper indicator warm-up.
    params_list = list(strat.param_sets()) or [{}]
    runs = []
    for p in params_list:
        sig = strat.signal(df, p)
        if sig is None:
            continue
        sig = sig.reindex(df.index).fillna(0.0)
        runs.append((p, sig, run_backtest(df, sig, costs)))

    start = df.index[0] + pd.Timedelta(days=warmup_days)
    t = start + pd.Timedelta(days=train_days)
    oos_start, end = t, df.index[-1]
    stitched = pd.Series(0.0, index=df.index)
    chosen = []
    while t <= end:
        t_end = t + pd.Timedelta(days=test_days)
        train = (df.index >= t - pd.Timedelta(days=train_days)) & (df.index < t)
        best_p, best_sig, best = None, None, -np.inf
        for p, sig, bt in runs:
            sc = _score(bt.returns[train])
            if sc > best:
                best_p, best_sig, best = p, sig, sc
        test = (df.index >= t) & (df.index < t_end)
        stitched[test] = best_sig[test]
        chosen.append((t.date().isoformat(), best_p))
        t = t_end
    # One backtest over the glued-together positions, so switching settings
    # between windows pays its trading costs like any other trade.
    bt = run_backtest(df, stitched, costs)
    oos = df.index >= oos_start
    return WalkForwardResult(strat.name, bt.returns[oos], bt.position[oos],
                             chosen, len(runs))

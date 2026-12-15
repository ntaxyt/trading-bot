"""Walk-forward testing for the day-trading lab (same idea as tradingbot/walkforward.py).

Repeat every `test_days`: look only at the past `train_days`, pick the
setting that did best there (after fees, with all day-trading limits on),
then trade the next `test_days` with that choice frozen. If no setting made
money in the training window (or traded too rarely to judge), the bot SITS
OUT for that window. Gluing the test windows together gives a track record
made only of data the bot had never seen when it chose.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .sim import Costs, DayResult, Limits, simulate_day


@dataclass
class Candidate:
    strategy: str
    params: dict
    signal: pd.Series
    res: DayResult | None = None

    @property
    def label(self) -> str:
        return self.strategy + "(" + ", ".join(f"{k}={v}" for k, v in self.params.items()) + ")"


@dataclass
class WFOut:
    name: str
    signal: pd.Series
    res: DayResult
    choices: list = field(default_factory=list)   # (window start, label or "sit out")

    @property
    def sat_out(self) -> float:
        return sum(1 for _, c in self.choices if c == "sit out") / max(1, len(self.choices))


def make_candidates(df, strategies, costs: Costs, limits: Limits) -> list[Candidate]:
    from .sim import stop_distance
    dist = stop_distance(df, limits)
    out = []
    for s in strategies:
        for p in s.grid or [{}]:
            c = Candidate(s.name, p, s.signal(df, p))
            c.res = simulate_day(df, c.signal, costs, limits, dist)
            out.append(c)
    return out


def _daily(cands):
    r = pd.concat({i: (1 + c.res.returns).resample("1D").prod() - 1 for i, c in enumerate(cands)}, axis=1)
    e = pd.concat({i: c.res.entries.resample("1D").sum() for i, c in enumerate(cands)}, axis=1)
    return r.fillna(0.0), e.fillna(0.0)


def pick(train_r: np.ndarray, train_e: np.ndarray, min_trades: int) -> int:
    """Index of the best candidate by daily Sharpe in the training window,
    or -1 (sit out) if none made money with enough trades."""
    if len(train_r) < 10:
        return -1
    mu = train_r.mean(axis=0)
    sd = train_r.std(axis=0)
    score = np.where(sd > 0, mu / np.where(sd > 0, sd, 1.0), 0.0)
    score = np.where(train_e.sum(axis=0) >= min_trades, score, -np.inf)
    best = int(np.argmax(score))
    return best if score[best] > 0 else -1


def walk_forward(df: pd.DataFrame, cands: list[Candidate], name: str, oos_start: pd.Timestamp,
                 costs: Costs = Costs(), limits: Limits = Limits(), train_days: int = 180,
                 test_days: int = 30, min_trades: int = 10) -> WFOut:
    r, e = _daily(cands)
    ridx = r.index
    idx = df.index
    stitched = pd.Series(0.0, index=idx)
    choices = []
    t = oos_start
    while t <= idx[-1]:
        t_end = t + pd.Timedelta(days=test_days)
        tr = (ridx >= t - pd.Timedelta(days=train_days)) & (ridx < t)
        best = pick(r.values[tr], e.values[tr], min_trades)
        if best >= 0:
            te = (idx >= t) & (idx < t_end)
            stitched[te] = cands[best].signal.values[te]
            choices.append((t.date().isoformat(), cands[best].label))
        else:
            choices.append((t.date().isoformat(), "sit out"))
        t = t_end
    res = simulate_day(df, stitched, costs, limits)
    return WFOut(name, stitched, res, choices)

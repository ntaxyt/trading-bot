"""Walk-forward (out-of-sample) testing on the realistic account simulator.

Repeat: look only at the past `train_days`, pick the settings (and, for the
"auto" bot, the strategy) that did best there, then trade the next
`test_days` with that choice frozen. Gluing those test periods together
gives a track record made only of data the bot had never seen when it made
its choice: the honest estimate of how it might do in the future.

The final glued-together positions are re-run through the simulator WITH
the daily loss limit and kill switch on, exactly like the live bot would.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .engine import RiskProfile, SimResult, simulate
from .metrics import summarize


@dataclass
class Candidate:
    strategy: str
    params: dict
    signal: pd.Series
    sim: SimResult | None = None

    @property
    def label(self) -> str:
        if not self.params:
            return self.strategy
        return self.strategy + "(" + ", ".join(f"{k}={v}" for k, v in self.params.items()) + ")"


@dataclass
class WFResult:
    name: str
    profile: str
    sim: SimResult                    # full controlled run (OOS part is what counts)
    oos_start: pd.Timestamp
    choices: list = field(default_factory=list)   # (window start, candidate label)
    n_candidates: int = 0
    median_candidate_sharpe: float = np.nan        # robustness: typical setting OOS
    signal: pd.Series | None = None                # the glued-together positions

    @property
    def returns(self) -> pd.Series:
        return self.sim.returns[self.sim.returns.index >= self.oos_start]

    @property
    def equity(self) -> pd.Series:
        r = self.returns
        return (1 + r).cumprod()

    def stats(self) -> dict:
        s = summarize(self.returns, self.sim.exposure[self.sim.exposure.index >= self.oos_start])
        ev = self.sim.events[self.sim.events.index >= self.oos_start].values
        from .engine import EV_DAILY, EV_KILL, EV_LIQ, EV_STOP, EV_BUST
        s.update(stops=int(((ev & EV_STOP) > 0).sum()), liquidations=int(((ev & EV_LIQ) > 0).sum()),
                 daily_halts=int(((ev & EV_DAILY) > 0).sum()), kill_switches=int(((ev & EV_KILL) > 0).sum()),
                 bust=bool(((ev & EV_BUST) > 0).any()))
        return s


def _sharpe(r: pd.Series) -> float:
    if len(r) < 10 or r.std() == 0:
        return 0.0
    return float(r.mean() / r.std())


def make_candidates(df, strategies) -> list[Candidate]:
    cands = []
    for strat in strategies:
        for p in (list(strat.param_sets()) or [{}]):
            sig = strat.signal(df, p)
            if sig is None:
                continue
            cands.append(Candidate(strat.name, p, sig.reindex(df.index).fillna(0.0)))
    return cands


def walk_forward(df: pd.DataFrame, candidates: list[Candidate], profile: RiskProfile,
                 name: str, oos_start: pd.Timestamp, train_days: int = 730,
                 test_days: int = 90) -> WFResult:
    # Raw (no daily-limit/kill-switch) run of every candidate, used for picking.
    for c in candidates:
        if c.sim is None or getattr(c, "_profile", None) != profile.name:
            c.sim = simulate(df, c.signal, profile, use_controls=False)
            c._profile = profile.name
    rets = np.column_stack([c.sim.returns.values for c in candidates])
    idx = df.index

    stitched = pd.Series(0.0, index=idx)
    choices = []
    t = oos_start
    while t <= idx[-1]:
        t_end = t + pd.Timedelta(days=test_days)
        tr = (idx >= t - pd.Timedelta(days=train_days)) & (idx < t)
        window = rets[tr]
        sd = window.std(axis=0)
        score = np.where(sd > 0, window.mean(axis=0) / np.where(sd > 0, sd, 1), 0.0)
        best = int(np.argmax(score))
        te = (idx >= t) & (idx < t_end)
        stitched[te] = candidates[best].signal[te]
        choices.append((t.date().isoformat(), candidates[best].label))
        t = t_end

    sim = simulate(df, stitched, profile, use_controls=True)
    oos = idx >= oos_start
    cand_sharpes = [_sharpe(pd.Series(rets[oos, j])) * np.sqrt(365.25 * 86400 / _bar_s(idx))
                    for j in range(rets.shape[1])]
    return WFResult(name, profile.name, sim, oos_start, choices, len(candidates),
                    float(np.median(cand_sharpes)), stitched)


def _bar_s(idx):
    return pd.Series(idx).diff().median().total_seconds()

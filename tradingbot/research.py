"""Run the full research: every strategy x every risk profile x every coin,
all tested walk-forward (out of sample). Saves results to reports/."""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from .backtest import Costs, run_backtest
from .data import attach_funding, load_funding, load_ohlcv
from dataclasses import replace

from .engine import PROFILES, simulate
from .metrics import summarize
from .ml import ml_signal
from .strategies import NEW_STRATEGIES, STRATEGIES

ALL_RULES = STRATEGIES + NEW_STRATEGIES
from .walkforward import Candidate, WFResult, make_candidates, walk_forward

# Trend-following and breakout family. In the walk-forward tests these were
# the only rule families that made money out of sample on every coin, which
# matches long-standing research on crypto and futures markets. The ensemble
# averages their (individually walk-forward-chosen) positions.
# v1.22: + atr_trail and trend_tstat (both beat the old team out of sample on
# all 4 coins in balanced/aggressive; see RESULTS.md and scripts/experiment_v122.py).
ENSEMBLE = ["sma_cross", "tsmom", "mtf_trend", "donchian", "breakout_volume",
            "atr_trail", "trend_tstat"]

SYMBOLS = {"BTCUSDT": "2017-08", "ETHUSDT": "2017-08", "BNBUSDT": "2017-11", "SOLUSDT": "2020-08"}
REPORT_DIR = Path(__file__).resolve().parent.parent / "reports"


def load_market(symbol: str, interval: str = "4h", end: str | None = None) -> pd.DataFrame:
    df = load_ohlcv(symbol, interval, start=SYMBOLS.get(symbol, "2017-08"), end=end)
    try:
        fund = load_funding(symbol, start="2019-09", end=end)
    except RuntimeError:
        fund = None
    return attach_funding(df, fund)


def oos_start_for(df: pd.DataFrame) -> pd.Timestamp:
    # 200 days for indicators to warm up + 2 years of training data.
    t = df.index[0] + pd.Timedelta(days=930)
    return pd.Timestamp(year=t.year, month=t.month, day=1, tz="UTC") + pd.offsets.MonthBegin(1)


def research_symbol(symbol: str, profiles=None, interval="4h", log=print, end=None):
    profiles = profiles or list(PROFILES)
    df = load_market(symbol, interval, end=end)
    oos = oos_start_for(df)
    log(f"{symbol}: {len(df)} candles {df.index[0].date()} -> {df.index[-1].date()}, "
        f"out-of-sample from {oos.date()}")
    t0 = time.time()
    cands = make_candidates(df, ALL_RULES)
    ml = Candidate("ml_gbm", {}, ml_signal(df, start=oos))
    log(f"  built {len(cands)} rule-based candidates + ML in {time.time() - t0:.0f}s")

    bh = run_backtest(df, pd.Series(1.0, index=df.index), Costs())
    bh_ret = bh.returns[bh.returns.index >= oos]
    rows, curves = [], {"buy_hold": (1 + bh_ret).cumprod()}
    rows.append({"symbol": symbol, "profile": "-", "strategy": "buy_hold",
                 **summarize(bh_ret, bh.position[bh.position.index >= oos]),
                 "n_candidates": 1})
    choices = {}
    for pname in profiles:
        prof = PROFILES[pname]
        groups = {s.name: [c for c in cands if c.strategy == s.name] for s in ALL_RULES}
        groups["ml_gbm"] = [ml]
        groups["auto"] = cands + [ml]
        results = {}
        for gname, group in groups.items():
            results[gname] = walk_forward(df, group, prof, gname, oos)
        ens_sig = sum(results[n].signal for n in ENSEMBLE) / len(ENSEMBLE)
        results["trend_ensemble"] = WFResult(
            "trend_ensemble", pname, simulate(df, ens_sig, prof), oos,
            n_candidates=sum(results[n].n_candidates for n in ENSEMBLE), signal=ens_sig)
        # Stress test: what if fees and slippage were double?
        harsh = replace(prof, fee=prof.fee * 2, slippage=prof.slippage * 2)
        results["trend_ensemble_2x_costs"] = WFResult(
            "trend_ensemble_2x_costs", pname, simulate(df, ens_sig, harsh), oos, signal=ens_sig)
        for gname, res in results.items():
            st = res.stats()
            rows.append({"symbol": symbol, "profile": pname, "strategy": gname, **st,
                         "n_candidates": res.n_candidates,
                         "median_setting_sharpe": res.median_candidate_sharpe})
            curves[f"{pname}/{gname}"] = res.equity
        choices[pname] = results["auto"].choices
        log(f"  {pname}: done ({time.time() - t0:.0f}s)")
    return pd.DataFrame(rows), curves, choices


def run_all(symbols=None, profiles=None, log=print, end=None):
    REPORT_DIR.mkdir(exist_ok=True)
    symbols = symbols or list(SYMBOLS)
    tables, all_curves, all_choices = [], {}, {}
    for s in symbols:
        t, curves, ch = research_symbol(s, profiles, log=log, end=end)
        tables.append(t)
        all_curves[s] = curves
        all_choices[s] = ch
    table = pd.concat(tables, ignore_index=True)
    table.to_csv(REPORT_DIR / "results.csv", index=False)
    eq = pd.concat({f"{s}/{k}": v for s, c in all_curves.items() for k, v in c.items()}, axis=1)
    eq.to_csv(REPORT_DIR / "equity_curves.csv.gz", compression="gzip")
    (REPORT_DIR / "auto_choices.json").write_text(json.dumps(all_choices, indent=1), encoding="utf-8")
    return table, all_curves, all_choices

"""v1.22 experiment: do the new rules and the trade-quality gates help OUT OF
SAMPLE? Everything was written down BEFORE running (no tuning afterwards):
  variants: base (5-rule team) | team7 (+atr_trail, +trend_tstat)
            gate_vote40 / gate_vote60 (skip when team agreement < 0.4 / 0.6)
            chop_half (halve size when the 20-day efficiency ratio < 0.25)
Run:  python scripts/experiment_v122.py [SYMBOL ...]
"""
import sys
import time
import json
from pathlib import Path

sys.path.insert(0, ".")
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from tradingbot.engine import PROFILES, simulate  # noqa: E402
from tradingbot.indicators import efficiency_ratio  # noqa: E402
from tradingbot.metrics import summarize  # noqa: E402
from tradingbot.research import ENSEMBLE, SYMBOLS, load_market, oos_start_for  # noqa: E402
from tradingbot.strategies import STRATEGY_BY_NAME  # noqa: E402
from tradingbot.walkforward import make_candidates, walk_forward  # noqa: E402

NEW = ["atr_trail", "trend_tstat"]
PROFS = ["safe", "balanced", "aggressive"]


def run(symbol):
    df = load_market(symbol)
    oos = oos_start_for(df)
    cands = {n: make_candidates(df, [STRATEGY_BY_NAME[n]]) for n in ENSEMBLE[:5] + NEW}
    rows = []
    for pn in PROFS:
        prof = PROFILES[pn]
        sigs = {n: walk_forward(df, cands[n], prof, n, oos).signal for n in ENSEMBLE[:5] + NEW}
        OLD = ENSEMBLE[:5]
        base = sum(sigs[n] for n in OLD) / 5
        team7 = sum(sigs[n] for n in OLD + NEW) / 7
        er = efficiency_ratio(df, 20)
        variants = {
            "base": base, "team7": team7,
            "gate_vote40": base.where(base.abs() >= 0.4, 0.0),
            "gate_vote60": base.where(base.abs() >= 0.6, 0.0),
            "chop_half": base.where(er >= 0.25, base * 0.5),
            "atr_trail_alone": sigs["atr_trail"], "trend_tstat_alone": sigs["trend_tstat"],
        }
        from dataclasses import replace
        harsh = replace(prof, fee=prof.fee * 2, slippage=prof.slippage * 2)
        variants["team7_2x_costs"] = team7
        for vn, sig in variants.items():
            res = simulate(df, sig, harsh if vn.endswith("2x_costs") else prof)
            r = res.returns[res.returns.index >= oos]
            rows.append({"symbol": symbol, "profile": pn, "variant": vn, **summarize(r)})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    syms = sys.argv[1:] or list(SYMBOLS)
    out = []
    for s in syms:
        t = time.time()
        out.append(run(s))
        print(s, f"{time.time() - t:.0f}s", flush=True)
    t = pd.concat(out)
    Path("reports").mkdir(exist_ok=True)
    t.to_csv("reports/experiment_v122.csv", index=False)
    pv = t.pivot_table(index=["profile", "variant"], columns="symbol", values="sharpe").round(2)
    pv["avg"] = pv.mean(axis=1).round(2)
    print(pv.to_string())
    dd = t.pivot_table(index=["profile", "variant"], columns="symbol", values="max_drawdown").round(2)
    print(dd.to_string())

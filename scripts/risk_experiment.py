"""Before vs after the risk guard, walk-forward, on the 4 risk profiles.

The bot's real trend-team signals are built walk-forward (settings re-chosen
every 90 days from the previous 2 years only), so every trade below is out of
sample. The account is split evenly between the coins, like the real bot.

Design period: guard settings were chosen looking only at DESIGN_END and before.
Check period: everything after; a check is kept only if it also helps there.

    python scripts/risk_experiment.py            # signals are cached in scratch/
"""
from __future__ import annotations

import json
import pickle
import sys
import time
from dataclasses import replace
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tradingbot import riskguard as G, riskport as P  # noqa: E402
from tradingbot.engine import PROFILE_LABELS, PROFILES  # noqa: E402
from tradingbot.live import ensemble_signal  # noqa: E402
from tradingbot.research import load_market  # noqa: E402
from tradingbot.tune import apply as tuned, filtered  # noqa: E402

COINS = ["BTC", "ETH", "BNB", "XRP", "ADA", "LTC"]          # all with walk-forward signals from Dec 2020
START = pd.Timestamp("2020-12-01", tz="UTC")
DESIGN_END = pd.Timestamp("2023-12-01", tz="UTC")
CACHE = ROOT / "scratch" / "risk_signals.pkl"


def load(profiles):
    frames = {c: load_market(c + "USDT") for c in COINS}
    sigs = pickle.loads(CACHE.read_bytes()) if CACHE.exists() else {}
    for p in profiles:
        prof, ms = tuned(PROFILES[p])
        for c in COINS:
            if (p, c) not in sigs:
                t = time.time()
                s, _ = ensemble_signal(frames[c], prof, START)
                sigs[(p, c)] = filtered(s.where(s.index >= START, 0.0), ms)
                print(f"  signal {p}/{c} {time.time() - t:.1f}s", flush=True)
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_bytes(pickle.dumps(sigs))
    return frames, sigs


def evaluate(frames, sigs, p, lim):
    prof, _ = tuned(PROFILES[p])
    sims = {c: P.fast_sim(frames[c], prof) for c in COINS}
    run = P.run(frames, {c: sigs[(p, c)] for c in COINS}, prof, lim, START, sim_fn=lambda c, s: sims[c](s))
    eq = run.equity
    return {"full": P.stats(eq, START), "design": P.stats(eq, START, DESIGN_END),
            "check": P.stats(eq, DESIGN_END), "iters": run.iterations}


def fmt(r):
    f = r["full"]
    return (f"yearly {f['yearly']:+7.1%}  worst {f['worst_drop']:7.1%}  ret/dd {f['ret_per_dd']:5.2f} | "
            f"design {r['design']['ret_per_dd']:5.2f}  check {r['check']['ret_per_dd']:5.2f} "
            f"({r['check']['yearly']:+.1%}/{r['check']['worst_drop']:.1%})")


def final(out_file=ROOT / "reports" / "risk_guard.json"):
    """Before vs after with the chosen LIMITS, on the main coins and on a second, wider set."""
    global COINS, START
    res = {}
    sets = {"main": (["BTC", "ETH", "BNB", "XRP", "ADA", "LTC"], pd.Timestamp("2020-12-01", tz="UTC")),
            "wider": (["BTC", "ETH", "BNB", "XRP", "ADA", "LTC", "LINK", "DOGE"], pd.Timestamp("2022-02-01", tz="UTC"))}
    for name, (coins, start) in sets.items():
        COINS, START = coins, start
        globals()["CACHE"] = ROOT / "scratch" / f"risk_signals_{name}.pkl"
        frames, sigs = load(list(PROFILES))
        for p in PROFILES:
            b = evaluate(frames, sigs, p, None)
            a = evaluate(frames, sigs, p, G.limits_for(p))
            res.setdefault(name, {})[p] = {"before": b, "after": a}
            print(f"{name:6} {PROFILE_LABELS[p]:<15} before {fmt(b)}\n{'':22}after  {fmt(a)}", flush=True)
    res["limits"] = {p: G.limits_for(p).describe() for p in PROFILES}
    res["periods"] = {k: [str(v[1].date()), DESIGN_END.date().isoformat()] for k, v in sets.items()}
    out_file.write_text(json.dumps(res, indent=1, default=float), encoding="utf-8")
    return res


if __name__ == "__main__":
    if sys.argv[1:] == ["final"]:
        final()
        sys.exit()
    profiles = sys.argv[1:] or list(PROFILES)
    import os
    if os.environ.get("WIDER"):
        COINS, START = ["BTC", "ETH", "BNB", "XRP", "ADA", "LTC", "LINK", "DOGE"], pd.Timestamp("2022-02-01", tz="UTC")
        CACHE = ROOT / "scratch" / "risk_signals_wider.pkl"
    frames, sigs = load(list(PROFILES))
    variants = json.loads((ROOT / "scratch" / "variants.json").read_text()) if (ROOT / "scratch" / "variants.json").exists() else {}
    for p in profiles:
        print(f"\n== {PROFILE_LABELS[p]} ==")
        print(f"  {'before':<28}", fmt(evaluate(frames, sigs, p, None)))
        base = G.RiskLimits(liq_buffer=0, max_cost_r=0)
        print(f"  {'guard, all off':<28}", fmt(evaluate(frames, sigs, p, base)))
        for name, ch in variants.items():
            t = time.time()
            r = evaluate(frames, sigs, p, replace(base, **ch))
            print(f"  {name:<28}", fmt(r), f"[{r['iters']} it, {time.time() - t:.0f}s]", flush=True)

"""Reality check: is the bot doing what its backtest promised?

Compares the journal's real daily results with what the backtest says the
current risk profile should do (reports/results.csv, trend_ensemble rows).
It answers one question: is this normal bad luck, or is something off?
Pure maths on files already on your computer. It never trades.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from . import journal as J

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "reports" / "results.csv"
MIN_DAYS = 14  # below this, one lucky or unlucky week would decide everything


def expected(profile: str, coins: list[str], path: Path | None = None) -> dict | None:
    """Backtest yearly return, yearly wobble and worst drop for this profile and these coins."""
    try:
        df = pd.read_csv(path or RESULTS)
    except (FileNotFoundError, pd.errors.EmptyDataError):
        return None
    df = df[(df["strategy"] == "trend_ensemble") & (df["profile"] == profile)]
    syms = {c.upper().replace("USDT", "") + "USDT" for c in coins}
    sub = df[df["symbol"].isin(syms)]
    if sub.empty:
        sub = df
    if sub.empty:
        return None
    return {"cagr": float(sub["cagr"].mean()), "vol": float(sub["volatility"].mean()),
            "max_dd": float(sub["max_drawdown"].mean()), "coins": sorted(s.replace("USDT", "") for s in sub["symbol"])}


def daily_returns(account: str, base=None) -> pd.Series:
    """Daily % results from the journal ('paper' or 'real'), oldest first."""
    rows = []
    for p in sorted((base or J.JOURNAL_DIR).glob("*.json")):
        d = J.load_day(p.stem, base)
        acc = (d or {}).get(account) or {}
        if acc.get("start") and acc.get("end") is not None:
            rows.append((p.stem, acc["end"] / acc["start"] - 1))
    return pd.Series([r for _, r in rows], index=[d for d, _ in rows], dtype=float)


def check(account: str, profile: str, coins: list[str], base=None, results: Path | None = None) -> dict:
    exp = expected(profile, coins, results)
    r = daily_returns(account, base)
    n = len(r)
    out = {"account": account, "profile": profile, "days": n, "expected": exp, "min_days": MIN_DAYS}
    if exp is None:
        return {**out, "verdict": "unknown", "title": "No backtest to compare with",
                "text": "The backtest results file is missing, so there is nothing to compare against."}
    if n == 0:
        return {**out, "verdict": "early", "title": "Waiting for data",
                "text": "No full days recorded yet. Come back after the bot has run for a while."}
    logs = np.log1p(r.clip(lower=-0.999).values)
    total = float(np.expm1(logs.sum()))
    eq = np.cumprod(1 + r.values)
    dd = float((eq / np.maximum.accumulate(np.r_[1.0, eq])[1:] - 1).min())
    mu = math.log1p(exp["cagr"]) / 365
    sd = max(exp["vol"], 1e-6) / math.sqrt(365)
    exp_total = math.expm1(mu * n)
    # How many "standard errors" below/above the backtest we are. Backtest wobble is the
    # worst case (the real mix of coins wobbles less), so this errs on the calm side.
    z = float((logs.sum() - mu * n) / (sd * math.sqrt(n)))
    out.update(total=total, expected_total=exp_total, worst_drop=dd, backtest_worst_drop=exp["max_dd"], z=round(z, 2))
    pct = lambda x: f"{x * 100:+.1f}%"  # noqa: E731
    if n < MIN_DAYS:
        return {**out, "verdict": "early", "title": "Too early to judge",
                "text": f"{n} of {MIN_DAYS} days recorded. A few days of results say almost nothing: "
                        f"so far {pct(total)} against about {pct(exp_total)} expected."}
    if dd < exp["max_dd"] * 1.25 and dd < -0.05:
        v, title = "worse", "Worse than the backtest ever was"
        text = (f"The worst drop so far is {pct(dd)}, deeper than the backtest's worst ({pct(exp['max_dd'])}). "
                "That is a reason to look closer: check the Risk guard and consider a calmer profile.")
    elif z < -2:
        v, title = "worse", "Clearly behind the backtest"
        text = (f"After {n} days: {pct(total)} against about {pct(exp_total)} expected. That gap is bigger than "
                "normal luck explains. Check Health, data sources and fees before adding money.")
    elif z < -1:
        v, title = "behind", "A bit behind the backtest"
        text = f"After {n} days: {pct(total)} against about {pct(exp_total)} expected. Within normal bad luck, keep watching."
    elif z > 1.5:
        v, title = "ahead", "Ahead of the backtest"
        text = f"After {n} days: {pct(total)} against about {pct(exp_total)} expected. Don't raise risk because of a lucky stretch."
    else:
        v, title = "ontrack", "On track with the backtest"
        text = f"After {n} days: {pct(total)} against about {pct(exp_total)} expected. Normal."
    return {**out, "verdict": v, "title": title, "text": text}


def bundle(profile: str, coins: list[str], base=None, results: Path | None = None) -> dict:
    return {"paper": check("paper", profile, coins, base, results), "real": check("real", profile, coins, base, results)}

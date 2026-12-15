"""Run the V3 day-trading research and write reports/daytrade_v3.json + .md.

For every coin x timeframe x strategy family (plus "auto", which may pick
any family), walk-forward test it, then stress it with fees doubled and with
market orders only, and compare with the 4h swing bot over the same dates.

Pass gates (from the V3 plan), per strategy family x timeframe:
  1. profitable after fees on at least 3 of 4 coins
  2. still profitable with fees and slippage doubled on at least 3 of 4 coins
  3. beats the 4h swing bot (higher yearly return, or makes money where the
     swing bot loses) on at least 3 of 4 coins
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

from .data import COINS, TIMEFRAMES, load_intraday
from .sim import Costs, Limits, simulate_day
from .strategies import STRATEGIES
from .walkforward import make_candidates, walk_forward

OOS_START = pd.Timestamp("2022-07-01", tz="UTC")
REPORT_DIR = Path(__file__).resolve().parent.parent.parent / "reports"
BASELINE_PROFILE = "balanced"  # "Standard" in the app


def stats(equity: pd.Series, start: pd.Timestamp) -> dict:
    eq = equity[equity.index >= start]
    if len(eq) < 2 or eq.iloc[0] <= 0:
        return {"total": float("nan"), "per_year": float("nan"), "max_drop": float("nan"), "sharpe": float("nan")}
    eq = eq / eq.iloc[0]
    years = (eq.index[-1] - eq.index[0]).total_seconds() / (365.25 * 86400)
    total = float(eq.iloc[-1] - 1)
    cagr = float(eq.iloc[-1] ** (1 / years) - 1) if eq.iloc[-1] > 0 and years > 0 else -1.0
    mdd = float((eq / eq.cummax() - 1).min())
    d = eq.resample("1D").last().pct_change().dropna()
    sharpe = float(d.mean() / d.std() * math.sqrt(365)) if d.std() > 0 else 0.0
    return {"total": total, "per_year": cagr, "max_drop": mdd, "sharpe": sharpe, "years": years}


def gate_check(per_coin: dict, baseline: dict) -> dict:
    """per_coin: coin -> {"per_year", "per_year_2x"}; baseline: coin -> per_year.
    Needs 3 of 4 coins (75%, rounded up) for each gate."""
    coins = list(per_coin)
    need = math.ceil(0.75 * len(coins)) if coins else 1
    prof = [c for c in coins if per_coin[c]["per_year"] > 0]
    prof2 = [c for c in coins if per_coin[c]["per_year_2x"] > 0]
    beats = []
    for c in coins:
        b = baseline.get(c)
        mine = per_coin[c]["per_year"]
        if b is None or (isinstance(b, float) and math.isnan(b)):
            continue
        if mine > b or (mine > 0 and b <= 0):
            beats.append(c)
    g = {"profitable": len(prof) >= need, "profitable_2x_fees": len(prof2) >= need,
         "beats_swing_bot": len(beats) >= need, "need": need,
         "coins_profitable": prof, "coins_profitable_2x": prof2, "coins_beating_swing": beats}
    g["passed"] = g["profitable"] and g["profitable_2x_fees"] and g["beats_swing_bot"]
    return g


def swing_baseline(symbol: str, start: pd.Timestamp, log=print) -> dict:
    """The current 4h swing bot (trend ensemble, Standard profile), walk-forward,
    measured over the same dates as the day-trading test."""
    from ..engine import PROFILES, simulate
    from ..research import ALL_RULES, ENSEMBLE, load_market, oos_start_for
    from ..walkforward import make_candidates as mk4h, walk_forward as wf4h
    df = load_market(symbol, "4h")
    oos = oos_start_for(df)
    prof = PROFILES[BASELINE_PROFILE]
    strats = [s for s in ALL_RULES if s.name in ENSEMBLE]
    cands = mk4h(df, strats)
    parts = [wf4h(df, [c for c in cands if c.strategy == s.name], prof, s.name, oos) for s in strats]
    sig = sum(p.signal for p in parts) / len(parts)
    sim = simulate(df, sig, prof)
    st = stats(sim.equity, max(start, oos))
    log(f"  4h swing bot {symbol}: {st['per_year']:+.1%}/yr, worst drop {st['max_drop']:.1%}")
    return st


def run_symbol_tf(symbol: str, tf: str, costs: Costs, limits: Limits, log=print,
                  oos_start: pd.Timestamp = OOS_START, df: pd.DataFrame | None = None) -> list[dict]:
    t0 = time.time()
    if df is None:
        df = load_intraday(symbol, tf)
    log(f"{symbol} {tf}: {len(df):,} candles {df.index[0].date()} -> {df.index[-1].date()}")
    cands = make_candidates(df, STRATEGIES, costs, limits)
    log(f"  {len(cands)} settings simulated in {time.time() - t0:.0f}s")
    groups = {s.name: [c for c in cands if c.strategy == s.name] for s in STRATEGIES}
    groups["auto"] = cands
    rows = []
    years = (df.index[-1] - oos_start).total_seconds() / (365.25 * 86400)
    for name, group in groups.items():
        wf = walk_forward(df, group, name, oos_start, costs, limits)
        res = wf.res
        st = stats(res.equity, oos_start)
        st2 = stats(simulate_day(df, wf.signal, costs.scaled(2), limits).equity, oos_start)
        stt = stats(simulate_day(df, wf.signal, costs, replace(limits, maker=False)).equity, oos_start)
        st0 = stats(simulate_day(df, wf.signal, costs.scaled(0), limits).equity, oos_start)
        rows.append({
            "coin": symbol.replace("USDT", ""), "timeframe": tf, "strategy": name,
            "per_year": st["per_year"], "total": st["total"], "max_drop": st["max_drop"],
            "sharpe": st["sharpe"], "trades": res.trades,
            "trades_per_day": res.trades / max(1e-9, years * 365.25),
            "win_rate": res.wins / res.trades if res.trades else float("nan"),
            "fees_pct": res.fees, "fees_pct_per_year": res.fees / years,
            "funding_pct": res.funding, "fill_rate": res.fill_rate,
            "stops": res.stops, "daily_halts": res.halts, "cooldowns": res.cooldowns,
            "per_year_2x": st2["per_year"], "max_drop_2x": st2["max_drop"],
            "per_year_taker": stt["per_year"], "per_year_no_fees": st0["per_year"],
            "sat_out": wf.sat_out, "choices": wf.choices,
        })
    log(f"  done in {time.time() - t0:.0f}s")
    return rows


def run_all(coins=None, timeframes=None, costs: Costs = Costs(), limits: Limits = Limits(),
            log=print, baseline: bool = True) -> dict:
    coins = coins or COINS
    timeframes = timeframes or TIMEFRAMES
    t0 = time.time()
    rows = []
    for tf in timeframes:
        for s in coins:
            rows.extend(run_symbol_tf(s, tf, costs, limits, log))
    base = {}
    if baseline:
        log("4h swing bot baseline (same dates)...")
        for s in coins:
            try:
                base[s.replace("USDT", "")] = swing_baseline(s, OOS_START, log)
            except Exception as exc:  # report it; gate 3 then can't pass for that coin
                log(f"  baseline {s} failed: {exc}")
    base_py = {c: v["per_year"] for c, v in base.items()}
    gates = {}
    for tf in timeframes:
        for name in [s.name for s in STRATEGIES] + ["auto"]:
            per = {r["coin"]: r for r in rows if r["timeframe"] == tf and r["strategy"] == name}
            gates[f"{name}@{tf}"] = gate_check(per, base_py)
    for r in rows:
        r["passes_gates"] = gates[f"{r['strategy']}@{r['timeframe']}"]["passed"]
    out = {
        "generated": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
        "test_window": {"from": OOS_START.date().isoformat(), "to": None},
        "method": {"walk_forward": "train 180 days, trade next 30 days, repeat; sit out if nothing made money",
                   "costs": asdict(costs), "limits": asdict(limits),
                   "baseline": f"4h swing bot trend ensemble, {BASELINE_PROFILE} profile, walk-forward"},
        "strategies": {s.name: s.plain for s in STRATEGIES},
        "rows": rows, "baseline": base, "gates": gates,
        "any_passed": any(g["passed"] for g in gates.values()),
        "runtime_min": (time.time() - t0) / 60,
    }
    return out


def _clean(o):
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else round(o, 6)
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, np.integer)):
        return _clean(o.item())
    return o


def _pct(x, signed=True):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "-"
    return f"{x:+.1%}" if signed else f"{x:.1%}"


def headline_table(out: dict) -> str:
    lines = ["| Strategy | TF | Coin | Yearly return | Worst drop | Trades | Fees paid (% of acct/yr) | Fees x2: yearly | Passes gates? |",
             "|---|---|---|---:|---:|---:|---:|---:|:---:|"]
    for r in out["rows"]:
        lines.append(f"| {r['strategy']} | {r['timeframe']} | {r['coin']} | {_pct(r['per_year'])} | "
                     f"{_pct(r['max_drop'])} | {r['trades']} | {_pct(r['fees_pct_per_year'], False)} | "
                     f"{_pct(r['per_year_2x'])} | {'YES' if r['passes_gates'] else 'no'} |")
    return "\n".join(lines)


def summary_md(out: dict) -> str:
    gates = out["gates"]
    passed = [k for k, g in gates.items() if g["passed"]]
    base = out["baseline"]
    rows = out["rows"]
    lines = ["# V3.0 day-trading research: results", "",
             f"*Generated {out['generated']}. Test window {out['test_window']['from']} to the end of the data, "
             "walk-forward (the bot never saw the period it was tested on).*", ""]
    if passed:
        lines += ["## Bottom line", "",
                  "These passed all three gates (profitable on 3 of 4 coins, still profitable with double fees, "
                  "beat the 4h swing bot): **" + ", ".join(passed) + "**.",
                  "", "That is a reason to paper-trade them (V3.1), not a promise of profit.", ""]
    else:
        lines += ["## Bottom line", "",
                  "**Nothing passed all three gates.** No day-trading strategy here is good enough to risk money on. "
                  "V3 stays a research lab for now, exactly as the plan said it would if this happened.", ""]
    lines += ["## Gate scorecard (per strategy and timeframe)", "",
              "| Strategy @ timeframe | Profitable (3/4 coins) | With 2x fees | Beats 4h swing bot | PASS |",
              "|---|:---:|:---:|:---:|:---:|"]
    yn = lambda b: "yes" if b else "no"
    for k, g in gates.items():
        lines.append(f"| {k} | {yn(g['profitable'])} ({len(g['coins_profitable'])}) | "
                     f"{yn(g['profitable_2x_fees'])} ({len(g['coins_profitable_2x'])}) | "
                     f"{yn(g['beats_swing_bot'])} ({len(g['coins_beating_swing'])}) | {'**YES**' if g['passed'] else 'no'} |")
    if base:
        lines += ["", "## 4h swing bot over the same dates (Standard profile)", "",
                  "| Coin | Yearly return | Worst drop |", "|---|---:|---:|"]
        for c, v in base.items():
            lines.append(f"| {c} | {_pct(v['per_year'])} | {_pct(v['max_drop'])} |")
    if rows:
        best = max(rows, key=lambda r: (r["per_year"] if r["per_year"] is not None else -9))
        maker = np.nanmean([r["per_year"] - r["per_year_taker"] for r in rows
                            if r["per_year"] is not None and r["per_year_taker"] is not None])
        lines += ["", "## What we learned", "",
                  f"- Best single result: {best['strategy']} on {best['coin']} {best['timeframe']} at "
                  f"{_pct(best['per_year'])}/yr (worst drop {_pct(best['max_drop'])}). One coin is not enough: it must work on 3 of 4.",
                  f"- Maker (limit) orders vs market orders: on average {maker:+.1%}/yr better with limit orders. "
                  "Fees are the biggest lever in day trading.",
                  f"- Before any fees, {sum(1 for r in rows if (r['per_year_no_fees'] or 0) > 0)} of {len(rows)} "
                  "results made money. Where that number is small, the strategy has no real edge at all; "
                  "where it is large but the after-fee results lose, fees are what kills it.",
                  "- The walk-forward is allowed to sit out when nothing worked recently; 'sat out' time is in the JSON."]
    lines += ["", "## Full table", "", headline_table(out), "",
              "Costs: Bybit standard tier, maker 0.020% / taker 0.055% per side, 0.02% slippage on market orders. "
              "Limits: 1% risk per trade, max 2x leverage, stop on every trade, max 6 trades/day per coin, "
              "3% daily loss cap, 4h cool-down after 3 losses in a row."]
    return "\n".join(lines) + "\n"


def write_reports(out: dict, report_dir: Path = REPORT_DIR) -> tuple[Path, Path]:
    report_dir.mkdir(exist_ok=True)
    clean = _clean(out)
    j = report_dir / "daytrade_v3.json"
    j.write_text(json.dumps(clean, indent=1), encoding="utf-8")
    m = report_dir / "daytrade_v3.md"
    m.write_text(summary_md(clean), encoding="utf-8")
    return j, m

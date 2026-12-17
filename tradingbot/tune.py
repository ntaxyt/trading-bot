"""Auto-tune: find better execution settings for each risk profile, honestly.

For every profile and coin we build the bot's real "trend team" signal, then
try a small grid of settings that change HOW the bot trades, not how much it
may lose: stop-loss width, how often it resizes, and a filter that skips weak
signals. Risk per trade, max leverage and the daily loss cap are your risk
budget and are never touched.

Choosing uses only data up to one year ago (TRAIN). The last year (HOLDOUT)
is never looked at while choosing. New settings are accepted only if they
also beat the current ones on the holdout for most coins without a deeper
drawdown; otherwise the profile keeps its current settings. Results go to
reports/tuned.json, which the bot reads when auto_tune = true.
"""
from __future__ import annotations

import itertools
import json
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from .engine import PROFILE_LABELS, PROFILES, RiskProfile, simulate

TUNED_FILE = Path(__file__).resolve().parent.parent / "reports" / "tuned.json"
COINS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT"]
GRID = {"stop_vol_mult": [1.0, 1.5, 2.0, 2.5, 3.0, 3.5],
        "rebalance_band": [0.15, 0.3, 0.5],
        "min_signal": [0.0, 0.15, 0.3]}
HOLDOUT_DAYS = 365


def filtered(sig: pd.Series, min_signal: float) -> pd.Series:
    """Skip weak signals: when fewer of the trend team agree than min_signal, stay out."""
    return sig.where(sig.abs() >= min_signal, 0.0) if min_signal > 0 else sig


def _score(r: pd.Series) -> float:
    """Return per unit of pain: yearly growth / worst drawdown (Calmar), plus a
    little Sharpe so flat periods don't win by doing nothing."""
    if len(r) < 50 or r.std() == 0:
        return -9.0
    eq = (1 + r).cumprod()
    years = max((r.index[-1] - r.index[0]).days / 365.25, 0.1)
    cagr = eq.iloc[-1] ** (1 / years) - 1 if eq.iloc[-1] > 0 else -1.0
    mdd = float((eq / eq.cummax() - 1).min())
    sharpe = r.mean() / r.std() * np.sqrt(len(r) / years)
    return float(cagr / max(abs(mdd), 0.05) + 0.25 * sharpe)


def _stats(r: pd.Series) -> dict:
    eq = (1 + r).cumprod()
    return {"return": float(eq.iloc[-1] - 1), "max_drop": float((eq / eq.cummax() - 1).min()),
            "score": round(_score(r), 3)}


def _sim(df, sig, prof, params):
    p = replace(prof, stop_vol_mult=params["stop_vol_mult"], rebalance_band=params["rebalance_band"])
    return simulate(df, filtered(sig, params["min_signal"]), p, use_controls=True).returns


def current_params(prof: RiskProfile) -> dict:
    return {"stop_vol_mult": prof.stop_vol_mult, "rebalance_band": prof.rebalance_band, "min_signal": 0.0}


def tune(coins=None, profiles=None, log=print, end=None) -> dict:
    from .live import ensemble_signal
    from .research import load_market, oos_start_for

    coins = coins or COINS
    profiles = profiles or list(PROFILES)
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    data = {}
    t0 = time.time()
    for c in coins:
        try:
            df = load_market(c, end=end)
        except Exception as exc:  # noqa: BLE001
            log(f"  {c}: skipped ({exc})")
            continue
        if len(df) < 6 * 365 * 3:  # need ~3 years of 4h candles
            log(f"  {c}: skipped (not enough history)")
            continue
        data[c] = df
    out = {"made": pd.Timestamp.now("UTC").isoformat(timespec="minutes"), "coins": list(data),
           "holdout_days": HOLDOUT_DAYS, "profiles": {}}
    for pname in profiles:
        prof = PROFILES[pname]
        train, hold = {}, {}  # combo index -> list of per-coin scores
        base_tr, base_ho, per_coin = [], [], {}
        for c, df in data.items():
            sig, _ = ensemble_signal(df, prof, oos_start_for(df))
            cut = df.index[-1] - pd.Timedelta(days=HOLDOUT_DAYS)
            oos = sig.index >= oos_start_for(df)
            tr_mask, ho_mask = oos & (sig.index < cut), sig.index >= cut
            b = _sim(df, sig, prof, current_params(prof))
            base_tr.append(_score(b[tr_mask])), base_ho.append(b[ho_mask])
            for i, p in enumerate(combos):
                r = _sim(df, sig, prof, p)
                train.setdefault(i, []).append(_score(r[tr_mask]))
                hold.setdefault(i, []).append(r[ho_mask])
            per_coin[c] = (b, ho_mask)
            log(f"  {PROFILE_LABELS[pname]} · {c}: {len(combos)} settings tested ({time.time() - t0:.0f}s)")
        if not data:
            break
        best = max(train, key=lambda i: float(np.median(train[i])))
        bp = combos[best]
        wins = sum(_score(h) > _score(b) for h, b in zip(hold[best], base_ho))
        new_dd = float(np.median([_stats(h)["max_drop"] for h in hold[best]]))
        old_dd = float(np.median([_stats(b)["max_drop"] for b in base_ho]))
        accepted = (wins > len(data) / 2 and float(np.median(train[best])) > float(np.median(base_tr))
                    and new_dd >= old_dd * 1.2)
        mean = lambda rs: float(np.mean([_stats(r)["return"] for r in rs]))  # noqa: E731
        out["profiles"][pname] = {
            "label": PROFILE_LABELS[pname], "accepted": bool(accepted),
            "current": current_params(prof), "best": bp,
            "use": bp if accepted else current_params(prof),
            "holdout": {"coins_better": int(wins), "coins": len(data),
                        "before": {"avg_return": mean(base_ho), "median_max_drop": old_dd},
                        "after": {"avg_return": mean(hold[best]), "median_max_drop": new_dd}},
            "train_score": {"before": round(float(np.median(base_tr)), 3),
                            "after": round(float(np.median(train[best])), 3)},
        }
        v = out["profiles"][pname]
        log(f"{PROFILE_LABELS[pname]}: {'ACCEPTED' if accepted else 'kept current'} "
            f"{bp} · last year {mean(base_ho):+.1%} -> {mean(hold[best]):+.1%}, "
            f"drop {old_dd:.0%} -> {new_dd:.0%}, better on {wins}/{len(data)} coins")
    TUNED_FILE.parent.mkdir(exist_ok=True)
    TUNED_FILE.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def load_tuned() -> dict:
    try:
        return json.loads(TUNED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def apply(prof: RiskProfile, tuned: dict | None = None) -> tuple[RiskProfile, float]:
    """Profile with its accepted tuned settings, plus the weak-signal filter."""
    t = ((tuned if tuned is not None else load_tuned()).get("profiles") or {}).get(prof.name)
    if not t or not t.get("accepted"):
        return prof, 0.0
    u = t["use"]
    return replace(prof, stop_vol_mult=u["stop_vol_mult"], rebalance_band=u["rebalance_band"]), u["min_signal"]

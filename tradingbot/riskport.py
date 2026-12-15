"""The risk guard applied to a whole portfolio of coins over time.

Used three ways, always with the same maths from riskguard.py:
* tests: run the bot's real signals for many coins through the guard and the
  account simulator, before vs after (scripts/risk_experiment.py);
* paper trading: the same run on live prices (paper.py);
* the latest candle's verdict per coin, for the dashboard and real trading.

How it works, per 4-hour candle (only data known at that candle's close):
1. Each coin's planned size comes from the engine's rule
   size = risk_per_trade / stop distance (capped at max leverage) x signal strength.
2. Per-coin checks shrink it: liquidation buffer, volatility burst, costs vs
   the stop, fractional-Kelly ceiling from the bot's own closed trades.
3. Portfolio checks shrink everyone: correlation-adjusted heat and net market
   (BTC-beta) exposure, measured on the last 30 days of daily moves.
4. Account rules (drawdown size cuts, weekly loss cap, losing-streak cool-down)
   need the account's own path, so they are found day by day: the rule for
   day d uses only the balance up to the end of day d-1. That is solved
   exactly by re-running the simulator from the first day whose rule changed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import riskguard as G
from .engine import RiskProfile, SimResult, daily_vol, simulate

CORR_DAYS = 30


def _utc64(x) -> np.ndarray:
    """datetime64 (UTC, no timezone) from a time Series or index, tz-aware or not."""
    x = pd.DatetimeIndex(x)
    return (x.tz_convert(None) if x.tz is not None else x).to_numpy()


def _day(index) -> np.ndarray:
    return ((index - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(days=1)).values.astype(np.int64)


@dataclass
class Features:
    index: pd.DatetimeIndex            # union of all coins' candles
    coins: list
    sd: np.ndarray                     # stop distance per bar x coin (share of price), NaN = unknown
    vol_ratio: np.ndarray              # recent 3-day / normal 30-day volatility
    funding_day: np.ndarray            # average funding paid per day lately (share of position)
    corr: np.ndarray                   # per bar: N x N correlation of daily moves, known at the close
    beta: np.ndarray                   # per bar x coin: beta to BTC (or the coins' average)


def features(frames: dict, prof: RiskProfile) -> Features:
    coins = list(frames)
    idx = frames[coins[0]].index
    for c in coins[1:]:
        idx = idx.union(frames[c].index)
    n, k = len(idx), len(coins)
    sd = np.full((n, k), np.nan)
    vr = np.full((n, k), np.nan)
    fd = np.zeros((n, k))
    closes = {}
    for j, c in enumerate(coins):
        df = frames[c]
        dv = daily_vol(df)
        bpd = max(1, int(round(86400 / pd.Series(df.index).diff().median().total_seconds())))
        r = np.log(df["close"]).diff()
        short = r.rolling(3 * bpd).std() * np.sqrt(bpd)
        sd[:, j] = (prof.stop_vol_mult * dv).reindex(idx).ffill().values if prof.stop_vol_mult > 0 else np.nan
        vr[:, j] = (short / dv).reindex(idx).ffill().values
        if "funding" in df:
            fd[:, j] = (df["funding"].abs().rolling(30 * bpd, min_periods=1).mean() * bpd).reindex(idx).ffill().fillna(0).values
        closes[c] = df["close"].resample("1D").last()
    daily = np.log(pd.DataFrame(closes)).diff()
    # correlation and beta from the last 30 days, applied from the NEXT day on
    corr_d = daily.rolling(CORR_DAYS, min_periods=10).corr()
    mkt = daily["BTC"] if "BTC" in daily else daily.mean(axis=1)
    cov = daily.rolling(CORR_DAYS, min_periods=10).cov(mkt)
    var = mkt.rolling(CORR_DAYS, min_periods=10).var()
    beta_d = cov.div(var, axis=0)
    days = daily.index
    cm = np.full((len(days), k, k), np.nan)
    if len(corr_d):
        vals = corr_d.values.reshape(len(days), k, k) if len(corr_d) == len(days) * k else None
        if vals is not None:
            cm = vals
    bar_day = idx.floor("1D")
    pos = days.searchsorted(bar_day) - 1          # last FULL day before this bar's day
    ok = pos >= 0
    corr = np.full((n, k, k), np.nan)
    corr[ok] = cm[pos[ok]]
    beta = np.full((n, k), 1.0)
    bv = beta_d.values
    beta[ok] = np.nan_to_num(bv[pos[ok]], nan=1.0)
    return Features(idx, coins, sd, vr, fd, corr, beta)


# ---------------------------------------------------------------- trades
def closed_trades(res: SimResult, sd: pd.Series | None = None) -> pd.DataFrame:
    """Closed trades from a simulation: close time, sign, and result in R
    (account change divided by the risk taken at entry)."""
    e = res.exposure.values
    eq = res.equity.values
    side = np.sign(e)
    out = []
    i, n = 0, len(e)
    sdv = sd.reindex(res.exposure.index).values if sd is not None else None
    while i < n:
        if side[i] == 0:
            i += 1
            continue
        s, j = side[i], i
        while j + 1 < n and side[j + 1] == s:
            j += 1
        if j == n - 1:
            break  # still open
        k = j + 1
        before = eq[i - 1] if i > 0 else 1.0
        pnl = eq[k] / before - 1 if before > 0 else 0.0
        risk = abs(e[i]) * (sdv[i] if sdv is not None and sdv[i] == sdv[i] else 0.05)
        out.append((res.exposure.index[k], s, pnl, pnl / risk if risk > 0 else 0.0))
        i = k
    return pd.DataFrame(out, columns=["time", "side", "pnl", "r"])


def rolling_stats(trades: pd.DataFrame, index: pd.DatetimeIndex, window: int = 150) -> list:
    """trade_stats of the last `window` trades closed BEFORE each bar (one dict per bar, shared objects)."""
    if trades.empty:
        return [None] * len(index)
    t = trades.sort_values("time", kind="stable")
    times, rs = _utc64(t["time"]), t["r"].values
    pos = np.searchsorted(times, _utc64(index), side="left")
    cache, out = {}, []
    for p in pos:
        if p not in cache:
            cache[p] = G.trade_stats(rs[max(0, p - window):p]) if p > 0 else None
        out.append(cache[p])
    return out


# ---------------------------------------------------------------- per-bar sizing checks
@dataclass
class Overlay:
    mult: pd.DataFrame                  # final pre-account multiplier per bar x coin
    parts: dict = field(default_factory=dict)   # name -> DataFrame of that check's multiplier
    heat: pd.Series | None = None       # correlation-adjusted heat after the checks
    net_beta: pd.Series | None = None


def overlay(frames: dict, signals: dict, prof: RiskProfile, lim: G.RiskLimits,
            feats: Features | None = None, stats: dict | None = None, weight: float | None = None) -> Overlay:
    """Multipliers in [0, 1] for each coin's signal. `stats`: coin -> list of
    per-bar trade_stats (for the Kelly ceiling), or None. `weight`: each coin's
    share of the whole account (default 1 / number of coins given); pass it when
    some coins have no prices or part of the money sits elsewhere."""
    f = feats or features(frames, prof)
    idx, coins = f.index, f.coins
    n, k = len(idx), len(coins)
    w = float(weight) if weight else 1.0 / k
    s = np.column_stack([signals[c].reindex(idx).fillna(0.0).clip(-1, 1).values for c in coins])
    sd = f.sd
    with np.errstate(divide="ignore", invalid="ignore"):
        base = np.where(sd > 0, np.minimum(prof.risk_per_trade / sd, prof.max_leverage), 0.0)
    base = np.nan_to_num(base)
    frac0 = base * np.abs(s)
    fut = prof.market == "futures"
    parts = {}
    # liquidation buffer
    m_liq = np.ones((n, k))
    if fut and lim.liq_buffer > 0:
        with np.errstate(divide="ignore", invalid="ignore"):
            lmax = 1.0 / (sd / lim.liq_buffer + prof.maintenance_margin)
            m_liq = np.where((frac0 > 1.0) & (frac0 > lmax), np.maximum(lmax, 1.0) / frac0, 1.0)
        m_liq = np.nan_to_num(m_liq, nan=1.0)
    parts["liquidation"] = m_liq
    # volatility burst
    m_vol = np.ones((n, k))
    if lim.vol_spike > 0:
        vr = np.nan_to_num(f.vol_ratio, nan=0.0)
        m_vol = np.where(vr > lim.vol_spike, np.maximum(0.25, lim.vol_spike / np.where(vr > 0, vr, 1)), 1.0)
    parts["volatility"] = m_vol
    # costs vs the stop
    m_cost = np.ones((n, k))
    if lim.max_cost_r > 0:
        fund = f.funding_day if fut else 0.0
        with np.errstate(divide="ignore", invalid="ignore"):
            cr = (2 * (prof.fee + prof.slippage) + fund * 5.0) / sd
        m_cost = np.where(np.nan_to_num(cr, nan=0.0) > lim.max_cost_r, 0.0, 1.0)
    parts["costs"] = m_cost
    # fractional-Kelly ceiling
    m_kel = np.ones((n, k))
    if lim.kelly_fraction > 0 and stats:
        for j, c in enumerate(coins):
            st = stats.get(c)
            if st is not None:
                m_kel[:, j] = [G.kelly_mult(x, prof.risk_per_trade, lim) for x in st]
    parts["kelly"] = m_kel
    per = m_liq * m_vol * m_cost * m_kel
    frac1 = frac0 * per
    sign = np.sign(s)
    # portfolio: correlation-adjusted heat and net market exposure
    r = sign * frac1 * np.nan_to_num(sd) * w
    C = np.where(np.isnan(f.corr), 1.0, f.corr)
    heat = np.sqrt(np.maximum(np.einsum("ti,tij,tj->t", r, C, r), 0.0))
    nb = np.sum(sign * frac1 * w * f.beta, axis=1)
    g = np.ones(n)
    if lim.heat_cap > 0:
        g = np.minimum(g, np.where(heat > lim.heat_cap, lim.heat_cap / np.where(heat > 0, heat, 1), 1.0))
    if lim.beta_cap > 0:
        g = np.minimum(g, np.where(np.abs(nb) > lim.beta_cap, lim.beta_cap / np.where(nb != 0, np.abs(nb), 1), 1.0))
    parts["portfolio"] = np.repeat(g[:, None], k, axis=1)
    mult = per * g[:, None]
    df = lambda a: pd.DataFrame(a, index=idx, columns=coins)  # noqa: E731
    return Overlay(df(mult), {kk: df(v) for kk, v in parts.items()},
                   pd.Series(heat * g, index=idx), pd.Series(nb * g, index=idx))


# ---------------------------------------------------------------- account rules over time
def account_rules(daily_eq: pd.Series, trades: pd.DataFrame, lim: G.RiskLimits) -> np.ndarray:
    """Multiplier for each day in daily_eq.index, using only days before it."""
    days = daily_eq.index
    out = np.ones(len(days))
    eq = daily_eq.values
    peak = -np.inf
    week_start = eq[0]
    tr = trades.sort_values("time", kind="stable") if not trades.empty else trades
    tdays = _utc64(tr["time"].dt.floor("1D")) if not tr.empty else np.array([], dtype="datetime64[ns]")
    pnls = tr["pnl"].values if not tr.empty else np.array([])
    ti, streak, cool_until = 0, 0, -1
    day64 = _utc64(days)
    for d in range(1, len(days)):
        prev = eq[d - 1]
        peak = max(peak, prev)
        if days[d].weekday() == 0 or d == 1:
            week_start = prev
        m = 1.0
        if lim.dd_start > 0 and peak > 0:
            m = min(m, G.drawdown_mult(1 - prev / peak, lim))
        if lim.weekly_loss_limit > 0 and week_start > 0 and prev / week_start - 1 <= -lim.weekly_loss_limit:
            m = 0.0
        if lim.streak_n > 0:
            while ti < len(pnls) and tdays[ti] < day64[d]:
                streak = streak + 1 if pnls[ti] < 0 else 0
                if streak >= lim.streak_n:
                    cool_until = d + int(np.ceil(lim.streak_days)) - 1
                    streak = 0
                ti += 1
            if d <= cool_until:
                m = min(m, lim.streak_cut)
        out[d] = m
    return out


def _needs_path(lim: G.RiskLimits) -> bool:
    return lim.dd_start > 0 or lim.weekly_loss_limit > 0 or lim.streak_n > 0


@dataclass
class PortfolioRun:
    equity: pd.Series                       # daily, whole account (starts at 1)
    sims: dict                              # coin -> SimResult
    signals: dict                           # coin -> signal actually traded
    overlay: Overlay | None
    day_mult: pd.Series | None
    iterations: int = 1


def run(frames: dict, signals: dict, prof: RiskProfile, lim: G.RiskLimits | None, start: pd.Timestamp,
        sim_fn=None, use_kelly_stats: bool = True, max_iter: int = 4000) -> PortfolioRun:
    """Trade every coin's signal through the guard (lim=None: no guard) and the
    simulator, with the account split evenly between coins from `start`."""
    sim_fn = sim_fn or (lambda c, sig: simulate(frames[c], sig, prof))
    coins = list(frames)
    if lim is None:
        sims = {c: sim_fn(c, signals[c]) for c in coins}
        return PortfolioRun(_portfolio(sims, start), sims, signals, None, None)
    feats = features(frames, prof)
    stats = None
    if lim.kelly_fraction > 0 and use_kelly_stats:
        base = {c: sim_fn(c, signals[c]) for c in coins}  # the un-guarded system's own record
        allt = pd.concat([closed_trades(base[c], pd.Series(feats.sd[:, j], index=feats.index))
                          for j, c in enumerate(coins)], ignore_index=True)
        pooled = rolling_stats(allt, feats.index, lim.kelly_window)
        stats = {c: pooled for c in coins}
    ov = overlay(frames, signals, prof, lim, feats, stats)
    pre = {c: signals[c] * ov.mult[c].reindex(signals[c].index).fillna(1.0) for c in coins}
    if not _needs_path(lim):
        sims = {c: sim_fn(c, pre[c]) for c in coins}
        return PortfolioRun(_portfolio(sims, start), sims, pre, ov, None)
    days = pd.date_range(pd.Timestamp(start).floor("1D"), feats.index[-1].floor("1D"), freq="1D")
    m = np.ones(len(days))
    it = 0
    while True:
        it += 1
        dm = pd.Series(m, index=days)
        sig = {c: pre[c] * dm.reindex(pre[c].index.floor("1D")).fillna(1.0).values for c in coins}
        sims = {c: sim_fn(c, sig[c]) for c in coins}
        eq = _portfolio(sims, start).reindex(days).ffill().fillna(1.0)
        trades = pd.concat([closed_trades(sims[c]) for c in coins], ignore_index=True)
        trades = trades[trades["time"] >= start] if not trades.empty else trades
        implied = account_rules(eq, trades, lim)
        diff = np.flatnonzero(np.abs(implied - m) > 1e-9)
        if not len(diff) or it >= max_iter:
            break
        m[diff[0]:] = implied[diff[0]:]
    return PortfolioRun(_portfolio(sims, start), sims, sig, ov, pd.Series(m, index=days), it)


def _portfolio(sims: dict, start) -> pd.Series:
    """Equal shares from `start`; each coin's share grows with its own trades (like the bot)."""
    curves = {}
    for c, r in sims.items():
        e = r.equity[r.equity.index >= start]
        if len(e) and e.iloc[0] > 0:
            curves[c] = (e / e.iloc[0]).resample("1D").last()
    tot = pd.concat(curves, axis=1).ffill().fillna(1.0).mean(axis=1)
    return tot


# ---------------------------------------------------------------- report numbers
def stats(eq: pd.Series, a=None, b=None) -> dict:
    e = eq[(eq.index >= a) if a is not None else slice(None)]
    if b is not None:
        e = e[e.index < b]
    e = e / e.iloc[0]
    yrs = max((e.index[-1] - e.index[0]).days / 365.25, 0.1)
    cagr = e.iloc[-1] ** (1 / yrs) - 1 if e.iloc[-1] > 0 else -1.0
    mdd = float((e / e.cummax() - 1).min())
    r = e.pct_change().dropna()
    sharpe = float(r.mean() / r.std() * np.sqrt(365)) if r.std() > 0 else 0.0
    return {"yearly": float(cagr), "worst_drop": mdd, "ret_per_dd": float(cagr / abs(mdd)) if mdd < 0 else np.nan,
            "sharpe": sharpe, "total": float(e.iloc[-1] - 1), "years": round(yrs, 2)}


def fast_sim(df: pd.DataFrame, prof: RiskProfile):
    """simulate(df, sig, prof) with the per-coin arrays prepared once: for the
    many re-runs the account rules need. Same numbers as simulate()."""
    from . import engine as E
    arr = E._schedule_arrays(df.index, prof, None)
    dv = daily_vol(df).values
    stopdist = np.where(arr["stop_vol_mult"] <= 0, -1.0, np.nan_to_num(arr["stop_vol_mult"] * dv, nan=0.0))
    step = E.bar_seconds(df.index)
    cooldown = int(prof.kill_cooldown_days * 86400 / step)
    funding = (df["funding"].values if "funding" in df else np.zeros(len(df))).astype(float)
    day = _day(df.index)
    o, h, l, c = (df[x].values.astype(float) for x in ("open", "high", "low", "close"))

    def run_(sig: pd.Series) -> SimResult:
        s = sig.reindex(df.index).astype(float).clip(-1, 1).fillna(0.0).values
        eq, expo, ev, fees, fund, nt, stp, liq, ent = E._simulate(
            o, h, l, c, funding, day, s, stopdist, arr["market"] > 0.5, arr["allow_short"] > 0.5,
            arr["max_leverage"], arr["risk_per_trade"], arr["daily_loss_limit"], arr["kill_switch_dd"],
            cooldown, arr["fee"], arr["slippage"], prof.maintenance_margin, prof.rebalance_band, True,
            arr["daily_profit_target"])
        equity = pd.Series(eq, index=df.index)
        prev = equity.shift(1).fillna(1.0)
        rets = (equity / prev.replace(0, np.nan) - 1).fillna(0.0)
        return SimResult(equity, rets, pd.Series(expo, index=df.index), pd.Series(ev, index=df.index), fees, fund, nt,
                         pd.Series(stp, index=df.index), pd.Series(liq, index=df.index), pd.Series(ent, index=df.index))
    return run_


# ---------------------------------------------------------------- the latest candle
def verdicts_now(frames: dict, signals: dict, prof: RiskProfile, lim: G.RiskLimits, n_coins: int | None = None,
                 book: G.Book | None = None, feats: Features | None = None, ov: Overlay | None = None,
                 open_risk: dict | None = None, weight: float | None = None) -> dict:
    """Verdict for every coin the bot wants to hold at the latest candle, plus
    one for the whole account. The size multiplier is the same one the
    simulator and the real trader apply (overlay), so the numbers always agree.
    open_risk: coin -> (share of the account lost if its stop is hit from the
    current price, leverage) for trades already open: they are scored on that."""
    f = feats or features(frames, prof)
    ov = ov or overlay(frames, signals, prof, lim, f, weight=weight or 1.0 / max(n_coins or len(f.coins), len(f.coins)))
    coins, i = f.coins, len(f.index) - 1
    k = len(coins)
    w = float(weight) if weight else 1.0 / max(n_coins or k, k)
    book = book or G.Book(kill_switch_dd=prof.kill_switch_dd)
    s = np.nan_to_num(np.array([float(signals[c].reindex(f.index).ffill().iloc[i]) for c in coins]), nan=0.0)
    sd = f.sd[i]
    C = np.where(np.isnan(f.corr[i]), 1.0, f.corr[i])
    mult = ov.mult.iloc[i].values
    g = float(ov.parts["portfolio"].iloc[i].values[0]) if k else 1.0
    heat = float(ov.heat.iloc[i]) if ov.heat is not None else 0.0
    per_only = G.with_limits(lim, heat_cap=0.0, beta_cap=0.0)
    am, _ = G.account_mult(book, lim)
    out = {}
    for j, c in enumerate(coins):
        if s[j] == 0 or not (sd[j] > 0):
            continue
        if s[j] < 0 and not prof.allow_short:
            continue
        frac0 = min(prof.risk_per_trade / sd[j], prof.max_leverage) * min(abs(s[j]), 1.0)
        same = [jj for jj in range(k) if jj != j and np.sign(s[jj]) == np.sign(s[j]) and mult[jj] > 0]
        p = G.Proposal(c, int(np.sign(s[j])), float(sd[j]), frac0, frac0 * sd[j] * w, w, prof.fee, prof.slippage,
                       float(f.funding_day[i, j]) if prof.market == "futures" else 0.0, prof.maintenance_margin,
                       float(f.vol_ratio[i, j]), float(f.beta[i, j]),
                       float(np.mean([C[j, jj] for jj in same])) if same else float("nan"),
                       prof.market == "futures")
        v = G.assess_trade(p, book, per_only, prof.risk_per_trade)
        scale = float(mult[j]) * am
        if lim.heat_cap > 0 or lim.beta_cap > 0:
            if g < 0.999:
                v.reasons.append((False, f"Coins tend to fall together: at full size all stops at once would cost "
                                  f"{heat / g:.1%} of the account (cap {lim.heat_cap:.0%}), so every trade is cut to {g:.0%}."))
            else:
                v.reasons.append((True, f"All the bot's stops together, from entry: about {heat:.1%} of the account"
                                  + (f" (cap {lim.heat_cap:.0%})." if lim.heat_cap else ".")))
        v.scale = scale
        v.action = G.BLOCK if scale <= 0.05 else (G.ALLOW if scale >= 0.999 else G.SHRINK)
        cr = v.numbers.get("cost_r") or 0.0
        live_r = (open_risk or {}).get(c)
        if live_r:
            p.risk_share, p.leverage = float(live_r[0]), float(live_r[1])
            v.reasons.insert(0, (live_r[0] <= 0.03, f"Open now: if its stop is hit you lose about {live_r[0]:.1%} of the "
                                 "account from here (profit already made counts)."))
            scale_for_score = 1.0
        else:
            scale_for_score = max(scale, 0.05)
        v.score = G.trade_score(p, book, v.numbers.get("liq_share") or 0.0, cr, scale_for_score)
        v.level = G._band(v.score)
        v.numbers.update(risk_pct=round(p.risk_share * scale_for_score * 100, 3),
                         leverage=round(p.leverage * scale_for_score, 3))
        out[c] = v
    nb = float(ov.net_beta.iloc[i]) if ov.net_beta is not None else 0.0
    b = G.Book(book.equity, book.peak, book.week_start, book.losing_streak, book.cooldown_left_days,
               book.kill_switch_dd, heat, nb, book.stats)
    gross = float(np.sum(np.abs(s) * np.nan_to_num(np.minimum(prof.risk_per_trade / np.where(sd > 0, sd, np.inf),
                                                                prof.max_leverage)) * mult) * w)
    open_total = sum(float(x[0]) for x in (open_risk or {}).values()) if open_risk else None
    return {"coins": out, "book": G.assess_book(b, lim, n_open=len(out), gross=gross, open_risk=open_total)}

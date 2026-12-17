"""Optional basket of memecoins and smaller altcoins.

Survivorship bias guard: the list was fixed up front by category (popular
memecoins and well-known small/mid-cap alts that were listed on Binance),
and it deliberately INCLUDES coins that collapsed or were delisted (LUNA,
FTT, WAVES, SRM, ANC, XEM, ...). Testing only today's winners would make
every strategy look brilliant.

Each coin is only tradable when it is "eligible" at that moment:
listed for at least 60 days and averaging at least $10M of daily trading
volume over the last 30 days (both known at the time, no hindsight).
"""
from __future__ import annotations

# symbol: first month with data in Binance's archive
MEMECOINS = {
    "DOGEUSDT": "2019-07", "SHIBUSDT": "2021-05", "PEPEUSDT": "2023-05",
    "FLOKIUSDT": "2023-05", "BONKUSDT": "2023-12", "WIFUSDT": "2024-03",
    "BOMEUSDT": "2024-03", "PEOPLEUSDT": "2021-12", "MEMEUSDT": "2023-11",
    "TURBOUSDT": "2024-09", "NEIROUSDT": "2024-09", "PNUTUSDT": "2024-11",
    "ACTUSDT": "2024-11", "TRUMPUSDT": "2025-01", "1000SATSUSDT": "2023-12",
}
SMALL_CAPS = {
    # collapsed or delisted
    "LUNAUSDT": "2020-08", "FTTUSDT": "2019-12", "WAVESUSDT": "2019-01",
    "SRMUSDT": "2020-08", "ANCUSDT": "2022-01", "LUNCUSDT": "2022-09",
    "XEMUSDT": "2020-11", "EOSUSDT": "2018-05", "MATICUSDT": "2019-04",
    # still trading
    "AVAXUSDT": "2020-09", "NEARUSDT": "2020-10", "APTUSDT": "2022-10",
    "ARBUSDT": "2023-03", "OPUSDT": "2022-06", "INJUSDT": "2020-10",
    "SUIUSDT": "2023-05", "SEIUSDT": "2023-08", "TIAUSDT": "2023-10",
    "FETUSDT": "2019-02",
}
UNIVERSE = {**MEMECOINS, **SMALL_CAPS}

from dataclasses import replace

import numpy as np
import pandas as pd

from .data import attach_funding, load_ohlcv
from .engine import PROFILES, RiskProfile, simulate
from .indicators import momentum, n_bars
from .metrics import summarize
from .strategies import SHORT_TERM, STRATEGY_BY_NAME, Strategy

TREND = ["sma_cross", "tsmom", "mtf_trend", "donchian", "breakout_volume"]
SHORT = ["pump_rider", "fast_breakout", "xs_momentum"]
MIN_LISTED_DAYS = 60
MIN_DAILY_DOLLAR_VOLUME = 10_000_000
MAX_COIN_WEIGHT = 0.20        # never more than 20% of the basket in one coin
MAX_BASKET_LEVERAGE = 3.0     # memecoins: leverage capped at 3x whatever the profile
SLIPPAGE = 0.003              # 0.3% per side: wider spreads, thinner order books


def basket_profile(p: RiskProfile, cost_mult: float = 1.0) -> RiskProfile:
    return replace(p, name=p.name, max_leverage=min(p.max_leverage, MAX_BASKET_LEVERAGE),
                   slippage=SLIPPAGE * cost_mult, fee=p.fee * cost_mult)


def load_basket(universe=None, end=None):
    universe = universe or UNIVERSE
    coins = {}
    for sym, start in universe.items():
        try:
            df = load_ohlcv(sym, "4h", start=start, end=end)
        except RuntimeError:
            continue
        # A trading halt of more than 2 days ends the coin's history here.
        # (LUNAUSDT was reused for a brand-new coin after the 2022 collapse,
        # and FTT was halted for 10 months; continuing across would invent
        # impossible profits.)
        gaps = pd.Series(df.index).diff() > pd.Timedelta(days=2)
        if gaps.any():
            df = df.iloc[: int(np.argmax(gaps.values))]
        coins[sym] = attach_funding(df, None)  # default funding rate
    return coins


def eligibility(df: pd.DataFrame) -> pd.Series:
    """Tradable at this bar's close? Uses only information known by then."""
    listed = np.arange(len(df)) >= n_bars(df, MIN_LISTED_DAYS)
    dollar = (df["close"] * df["volume"]).rolling(n_bars(df, 30)).sum() / 30
    return pd.Series(listed & (dollar >= MIN_DAILY_DOLLAR_VOLUME).values, index=df.index)


def xs_momentum_signals(coins, elig, lookback, top_k):
    """Coin ranking: once a day, hold the `top_k` eligible coins with the
    strongest `lookback`-day rise (if positive) and short the `top_k` weakest
    (if falling). The rest: no position."""
    idx = elig.index
    mom = pd.DataFrame({s: momentum(df, lookback).reindex(idx) for s, df in coins.items()})
    mom = mom.where(elig)
    rank_hi = mom.rank(axis=1, ascending=False)
    rank_lo = mom.rank(axis=1, ascending=True)
    sig = pd.DataFrame(0.0, index=idx, columns=mom.columns)
    sig[(rank_hi <= top_k) & (mom > 0)] = 1.0
    sig[(rank_lo <= top_k) & (mom < 0)] = -1.0
    daily = idx.hour == 20  # decide on the day's last 4h close, hold a day
    sig = sig.where(pd.Series(daily, index=idx), np.nan).ffill().fillna(0.0)
    return {s: sig[s].reindex(coins[s].index).fillna(0.0) for s in coins}


XS = Strategy("xs_momentum", "short_term", None,
              {"lookback": [3, 7, 14, 30], "top_k": [3, 5]}, "Coin-ranking momentum")


class Basket:
    def __init__(self, coins):
        self.coins = coins
        start = min(df.index[0] for df in coins.values())
        end = max(df.index[-1] for df in coins.values())
        self.idx = pd.date_range(start, end, freq="4h")
        self.elig = pd.DataFrame({s: eligibility(df).reindex(self.idx).fillna(False).astype(bool)
                                  for s, df in coins.items()})
        # Weight of each coin's sub-account for the NEXT bar (decided at close).
        n = self.elig.sum(axis=1)
        w = self.elig.div(np.maximum(n, 1 / MAX_COIN_WEIGHT), axis=0)
        self.weights = w.shift(1).fillna(0.0)
        self.cands = []      # (strategy, params, {sym: signal})

    def build_candidates(self, names):
        for name in names:
            if name == "xs_momentum":
                for p in XS.param_sets():
                    self.cands.append((name, p, xs_momentum_signals(self.coins, self.elig, **p)))
                continue
            strat = STRATEGY_BY_NAME[name]
            for p in strat.param_sets():
                sigs = {}
                for s, df in self.coins.items():
                    sig = strat.signal(df, p)
                    if sig is None:
                        break
                    sigs[s] = sig
                else:
                    self.cands.append((name, p, sigs))

    def gated(self, sigs):
        """Signals switched off whenever a coin isn't eligible."""
        return {s: sig.where(self.elig[s].reindex(sig.index).fillna(False), 0.0)
                for s, sig in sigs.items()}

    def basket_returns(self, sigs, prof, use_controls=False):
        rets = pd.DataFrame(0.0, index=self.idx, columns=list(self.coins))
        for s, sig in sigs.items():
            res = simulate(self.coins[s], sig, prof, use_controls=use_controls)
            rets[s] = res.returns.reindex(self.idx).fillna(0.0)
        return (rets * self.weights).sum(axis=1), rets

    def walk_forward(self, names, prof, oos_start, train_days=365, test_days=90):
        group = [c for c in self.cands if c[0] in names]
        R = np.column_stack([self.basket_returns(self.gated(c[2]), prof)[0].values for c in group])
        idx = self.idx
        stitched = {s: pd.Series(0.0, index=df.index) for s, df in self.coins.items()}
        choices, t = [], oos_start
        while t <= idx[-1]:
            tr = (idx >= t - pd.Timedelta(days=train_days)) & (idx < t)
            w = R[tr]
            sd = w.std(axis=0)
            score = np.where(sd > 0, w.mean(axis=0) / np.where(sd > 0, sd, 1), -np.inf)
            b = int(np.argmax(score))
            name, p, sigs = group[b]
            for s, sig in sigs.items():
                m = (sig.index >= t) & (sig.index < t + pd.Timedelta(days=test_days))
                stitched[s][m] = sig[m]
            choices.append((t.date().isoformat(), name + str(p)))
            t += pd.Timedelta(days=test_days)
        return stitched, choices

    def evaluate(self, sigs, prof, oos_start):
        r, per_coin = self.basket_returns(self.gated(sigs), prof, use_controls=True)
        r = r[r.index >= oos_start]
        return r, per_coin[per_coin.index >= oos_start]

    def buy_hold(self, oos_start):
        ones = {s: pd.Series(1.0, index=df.index) for s, df in self.coins.items()}
        prof = replace(PROFILES["safe"], slippage=SLIPPAGE, stop_vol_mult=0,
                       daily_loss_limit=1.0, kill_switch_dd=1.0)
        r, _ = self.basket_returns(self.gated(ones), prof)
        return r[r.index >= oos_start]


def run_basket(end=None, oos_start="2021-01-01", log=print):
    coins = load_basket(end=end)
    b = Basket(coins)
    oos = pd.Timestamp(oos_start, tz="UTC")
    log(f"Basket: {len(coins)} coins; eligible at test start: {int(b.elig.loc[oos].sum())}")
    b.build_candidates(TREND + SHORT)
    log(f"  {len(b.cands)} candidate settings built")
    rows, curves = [], {}
    bh = b.buy_hold(oos)
    curves["buy_hold"] = (1 + bh).cumprod()
    rows.append({"profile": "-", "strategy": "buy_hold", **summarize(bh)})
    for pname, base in PROFILES.items():
        prof = basket_profile(base)
        harsh = basket_profile(base, cost_mult=2.0)
        picked = {}
        for name in TREND + SHORT:
            picked[name], _ = b.walk_forward([name], prof, oos)
        teams = {
            "trend_team": TREND,
            "short_term_team": SHORT,
        }
        for team, members in teams.items():
            picked[team] = {s: sum(picked[m][s] for m in members) / len(members) for s in coins}
        for name, sigs in picked.items():
            r, per = b.evaluate(sigs, prof, oos)
            st = summarize(r)
            st["coins_traded"] = int((per.abs().sum() > 0).sum())
            rows.append({"profile": pname, "strategy": name, **st})
            curves[f"{pname}/{name}"] = (1 + r).cumprod()
        for team in teams:
            r, _ = b.evaluate(picked[team], harsh, oos)
            rows.append({"profile": pname, "strategy": team + "_2x_costs", **summarize(r)})
        log(f"  {pname} done")
    return pd.DataFrame(rows), pd.DataFrame(curves), b


def live_basket_view(offline: bool = False, mode: str | None = None) -> str:
    """What the basket's trend team would hold right now."""
    from . import settings as S
    from .live import recent_candles
    s = S.load()
    prof = basket_profile(S.profile_from({**s, "mode": mode or s["mode"]}))
    coins = load_basket()
    if not offline:
        for sym, df in list(coins.items()):
            try:
                fresh = recent_candles(sym, df.index[-1] + pd.Timedelta(hours=4))
            except Exception:
                continue  # delisted or unavailable now
            now = pd.Timestamp.now(tz="UTC")
            fresh = fresh[fresh.index + pd.Timedelta(hours=4) <= now]
            if len(fresh):
                fresh["funding"] = df["funding"].iloc[-1]
                coins[sym] = pd.concat([df, fresh[df.columns]])
    b = Basket(coins)
    b.build_candidates(TREND)
    start = b.idx[-1] - pd.Timedelta(days=120)
    picked = {}
    for name in TREND:
        picked[name], _ = b.walk_forward([name], prof, start)
    team = {sym: sum(picked[m][sym] for m in TREND) / len(TREND) for sym in coins}
    team = b.gated(team)
    last = b.idx[-1]
    money = s["max_money"] * s["basket_share"] / 100
    n_elig = int(b.elig.loc[last].sum())
    w = 1 / max(n_elig, 1 / MAX_COIN_WEIGHT)
    lines = [f"MEMECOIN / SMALL-COIN BASKET (experimental), mode {prof.name}, leverage capped at {prof.max_leverage:g}x",
             f"  {n_elig} coins pass the liquidity filter now; each gets at most {w:.0%} of the basket "
             f"({w * money:,.0f} USDT of your {money:,.0f} basket money).", ""]
    rows = []
    for sym, sig in team.items():
        if sym not in b.elig or not b.elig.loc[last, sym]:
            continue
        v = float(sig.iloc[-1])
        if v < 0 and not prof.allow_short:
            v = 0.0
        rows.append((abs(v), sym, v))
    for _, sym, v in sorted(rows, reverse=True):
        side = "LONG" if v > 0 else ("SHORT" if v < 0 else "out")
        lines.append(f"  {sym.replace('USDT', ''):<9} team vote {v:+.2f}  -> {side}")
    lines += ["", "  Reminder: in the tests the basket made only small profits that disappeared when "
              "fees were doubled. Treat it as an experiment with small money."]
    return "\n".join(lines)

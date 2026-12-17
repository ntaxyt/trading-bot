import math

import numpy as np
import pandas as pd
import pytest

from tradingbot import riskguard as G, riskport as P
from tradingbot import settings as S
from tradingbot.broker import FakeBroker
from tradingbot.engine import PROFILES, RiskProfile, simulate
from tradingbot.live_trader import LiveTrader
from tests.test_backtest import make_df


def frames(k=4, n=1500, common=0.8):
    """k coins that mostly move together (like crypto)."""
    rng = np.random.default_rng(7)
    mkt = rng.normal(0, 0.02, n)
    idx = pd.date_range("2022-01-01", periods=n, freq="4h", tz="UTC")
    out = {}
    for j, c in enumerate(["BTC", "ETH", "SOL", "XRP", "ADA", "BNB"][:k]):
        r = common * mkt + (1 - common) * rng.normal(0, 0.02, n)
        close = 100 * np.exp(np.cumsum(r))
        op = np.r_[close[0], close[:-1]]
        out[c] = pd.DataFrame({"open": op, "high": np.maximum(op, close) * 1.005,
                               "low": np.minimum(op, close) * 0.995, "close": close, "volume": 1.0}, index=idx)
    return out


def trend_signals(fr):
    return {c: np.sign(df.close - df.close.rolling(60).mean()).fillna(0.0) for c, df in fr.items()}


# ---------------------------------------------------------------- building blocks
def test_liquidation_maths():
    assert G.liq_distance(1.0) == math.inf
    assert G.liq_distance(10, 0.005) == pytest.approx(0.095)
    lmax = G.max_leverage_for_stop(0.05, 0.5, 0.005)
    # at that leverage the stop is exactly half way to liquidation
    assert 0.05 == pytest.approx(0.5 * G.liq_distance(lmax, 0.005))


def test_correlated_heat_between_sum_and_root_sum_squares():
    r = [0.01, 0.01, 0.01]
    ones = [[1] * 3] * 3
    eye = [[1 if i == j else 0 for j in range(3)] for i in range(3)]
    assert G.correlated_heat(r, ones) == pytest.approx(0.03)
    assert G.correlated_heat(r, eye) == pytest.approx(math.sqrt(3) * 0.01)
    assert G.correlated_heat([0.01, -0.01], [[1, 1], [1, 1]]) == pytest.approx(0.0)  # long + short of the same thing


def test_drawdown_cut_is_gradual_and_restores():
    lim = G.RiskLimits(dd_start=0.10, dd_full=0.30, dd_floor=0.25)
    vals = [G.drawdown_mult(d, lim) for d in (0.0, 0.10, 0.15, 0.20, 0.30, 0.50)]
    assert vals[0] == vals[1] == 1.0 and vals[-1] == vals[-2] == 0.25
    assert vals == sorted(vals, reverse=True)
    assert G.drawdown_mult(0.0, G.RiskLimits()) == 1.0  # off by default


def test_kelly_is_a_ceiling_only():
    st = G.trade_stats([2, 2, -1, -1, -1] * 20)          # 40% wins, 2R payoff -> Kelly 10%
    assert st["kelly"] == pytest.approx(0.1)
    on = G.RiskLimits(kelly_fraction=0.5, kelly_shrinks=True)
    assert G.kelly_mult(st, 0.02, on) == 1.0              # 2% risk is under half-Kelly (5%): untouched
    assert G.kelly_mult(st, 0.10, on) == pytest.approx(0.5)  # 10% is over: cut, never grown
    assert G.kelly_mult(st, 0.10, G.RiskLimits(kelly_fraction=0.5)) == 1.0  # warning-only by default


def prop(**kw):
    base = dict(coin="BTC", side=1, stop_dist=0.05, leverage=1.0, risk_share=0.005, weight=0.25,
                fee=0.0005, slippage=0.0005, futures=True, vol_ratio=1.0)
    base.update(kw)
    return G.Proposal(**base)


def test_assess_allows_a_normal_trade():
    v = G.assess_trade(prop(), G.Book(), G.RiskLimits())
    assert v.action == G.ALLOW and v.scale == 1 and v.score < 25 and all(ok for ok, _ in v.reasons)


def test_assess_cuts_leverage_before_liquidation():
    v = G.assess_trade(prop(stop_dist=0.06, leverage=10, risk_share=0.15), G.Book(), G.RiskLimits(liq_buffer=0.5))
    assert v.action == G.SHRINK
    lev = 10 * v.scale
    assert 0.06 <= 0.5 * G.liq_distance(lev) + 1e-9
    assert any("liquidation" in t for ok, t in v.reasons if not ok)


def test_assess_blocks_when_costs_eat_the_trade():
    v = G.assess_trade(prop(stop_dist=0.004), G.Book(), G.RiskLimits(max_cost_r=0.35))
    assert v.action == G.BLOCK and v.scale == 0


def test_assess_heat_cap_and_account_rules():
    v = G.assess_trade(prop(risk_share=0.02), G.Book(heat=0.02), G.RiskLimits(heat_cap=0.03))
    assert v.action == G.SHRINK and 0 < v.scale < 1
    weekly = G.Book(equity=0.9, peak=1.0, week_start=1.0)
    assert G.assess_trade(prop(), weekly, G.RiskLimits(weekly_loss_limit=0.08)).action == G.BLOCK


def test_score_floors_match_simple_rating():
    assert G.trade_score(prop(risk_share=0.06), G.Book(), 0, 0) >= 75
    assert G.trade_score(prop(risk_share=0.035), G.Book(), 0, 0) >= 50
    assert G.trade_score(prop(leverage=6), G.Book(), 0, 0) >= 75
    assert G.trade_score(prop(risk_share=0.002), G.Book(), 0, 0) < 25


def test_every_profile_has_limits_and_maximum_growth_caps_heat():
    for k in PROFILES:
        lim = G.limits_for(k)
        assert lim.liq_buffer > 0 and lim.max_cost_r > 0 and lim.heat_cap > 0
    assert G.limits_for("extreme").heat_cap == 0.03


# ---------------------------------------------------------------- portfolio
def test_no_guard_equals_plain_simulator():
    fr = frames()
    sig = trend_signals(fr)
    prof = PROFILES["balanced"]
    start = fr["BTC"].index[300]
    run = P.run(fr, sig, prof, None, start)
    for c in fr:
        assert np.allclose(run.sims[c].equity.values, simulate(fr[c], sig[c], prof).equity.values)
    fast = P.fast_sim(fr["ETH"], prof)(sig["ETH"])
    assert np.allclose(fast.equity.values, simulate(fr["ETH"], sig["ETH"], prof).equity.values)


def test_overlay_only_shrinks_and_respects_heat_cap():
    fr = frames(k=5, common=0.95)
    sig = trend_signals(fr)
    prof = PROFILES["extreme"]
    lim = G.RiskLimits(heat_cap=0.03)
    ov = P.overlay(fr, sig, prof, lim)
    m = ov.mult.values
    assert np.all((m >= 0) & (m <= 1))
    assert (m < 1).any()                                # all coins long together: the cap bites
    assert np.nanmax(ov.heat.values) <= 0.03 + 1e-9


def test_account_rules_never_look_ahead():
    days = pd.date_range("2023-01-02", periods=60, freq="1D", tz="UTC")
    eq = pd.Series(np.r_[np.linspace(1, 0.8, 30), np.linspace(0.8, 1.1, 30)], index=days)
    tr = pd.DataFrame(columns=["time", "side", "pnl", "r"])
    lim = G.RiskLimits(dd_start=0.05, dd_full=0.2, weekly_loss_limit=0.05)
    full = P.account_rules(eq, tr, lim)
    for d in (10, 25, 40):
        cut = eq.copy()
        cut.iloc[d:] = 5.0  # wildly different future
        assert np.array_equal(P.account_rules(cut, tr, lim)[:d + 1], full[:d + 1])
    assert full.min() < 1


def test_path_rules_are_self_consistent():
    fr = frames(k=3)
    sig = trend_signals(fr)
    prof = PROFILES["aggressive"]
    start = fr["BTC"].index[300]
    lim = G.RiskLimits(dd_start=0.03, dd_full=0.15, streak_n=3, liq_buffer=0, max_cost_r=0)
    run = P.run(fr, sig, prof, lim, start)
    eq = run.equity.reindex(run.day_mult.index).ffill().fillna(1.0)
    trades = pd.concat([P.closed_trades(run.sims[c]) for c in fr], ignore_index=True)
    trades = trades[trades["time"] >= start]
    assert np.allclose(P.account_rules(eq, trades, lim), run.day_mult.values)  # the rules it used = rules on its own path


def test_verdicts_now_per_coin_and_account():
    fr = frames(k=4, common=0.95)
    sig = {c: pd.Series(1.0, index=df.index) for c, df in fr.items()}
    v = P.verdicts_now(fr, sig, PROFILES["extreme"], G.limits_for("extreme"))
    assert set(v["coins"]) == set(fr)
    for x in v["coins"].values():
        assert x.action == G.SHRINK and 0 < x.scale < 1 and 0 <= x.score <= 100
        assert any("together" in t for ok, t in x.reasons if not ok)
    d = v["book"].to_dict()
    assert 0 <= d["score"] <= 100 and d["reasons"]


# ---------------------------------------------------------------- real-money gate
@pytest.fixture
def live(tmp_path):
    sp = tmp_path / "settings.toml"
    s = S.defaults()
    s.update(coins=["BTC", "ETH"], max_money=1000.0, mode="balanced", live_enabled=True)
    S.save(s, sp)
    fr = frames(k=2, n=2000)
    broker = FakeBroker({c: float(fr[c].close.iloc[-1]) for c in fr}, cash=1000.0, market="futures")
    msgs = []
    lt = LiveTrader(broker_factory=lambda s, m: broker, data_fn=lambda c, s: fr[c],
                    signal_fn=lambda d, p: 1.0, notify=msgs.append, state_dir=tmp_path / "live", settings_path=sp)
    return lt, broker, msgs


def test_live_gate_scale_only_shrinks(live):
    lt, broker, _ = live
    lt.monitor()
    s, prof = lt.settings(), lt.profile(lt.settings())
    lt._trade_coin("ETH", s, prof, 500.0, scale=1.0)
    full = abs(broker.position("ETH"))
    lt._trade_coin("ETH", s, prof, 500.0, scale=0.0)     # blocked: closes, no position
    assert full > 0 and broker.position("ETH") == 0
    lt._trade_coin("ETH", s, prof, 500.0, scale=5.0)     # a bigger number is ignored: same size as 1.0
    assert abs(broker.position("ETH")) == pytest.approx(full, rel=0.02)


def test_live_on_candle_records_verdicts(live):
    lt, broker, msgs = live
    lt.monitor()
    lt.on_candle()
    g = lt.status()["guard"]
    assert set(g["coins"]) == {"BTC", "ETH"} and "score" in g["book"]
    assert broker.position("BTC") > 0


def test_live_guard_failure_trades_as_before(live, monkeypatch):
    lt, broker, msgs = live
    monkeypatch.setattr(P, "verdicts_now", lambda *a, **k: 1 / 0)
    lt.monitor()
    lt.on_candle()
    assert broker.position("BTC") > 0 and any("Risk guard skipped" in m for m in msgs)


def test_verdict_json_has_plain_types():
    import json
    v = G.assess_trade(prop(risk_share=np.float64(0.05)), G.Book(), G.RiskLimits())
    v.reasons.append((np.float64(0.2) <= 0.03, "numpy bool"))
    d = json.loads(json.dumps(v.to_dict()))
    assert d["reasons"][-1]["ok"] is False


def test_paper_guard_keeps_each_profile_for_its_own_time(tmp_path, monkeypatch):
    """Switching profile must not re-shape trades made under the old one."""
    import tradingbot.paper as PA
    fr = frames(k=4, common=0.95)
    sig = {c: pd.Series(1.0, index=df.index) for c, df in fr.items()}
    prep = {c: (c + "USDT", fr[c], fr[c].index[0], sig[c], {}) for c in fr}
    acct = PA.PaperAccount.__new__(PA.PaperAccount)
    acct.st = {"guard_since": fr["BTC"].index[0].isoformat()}
    t_switch = fr["BTC"].index[1000]
    ext, safe = PROFILES["extreme"], PROFILES["safe"]
    only_ext, *_ = acct._guard(prep, ext, 0.25, [(fr["BTC"].index[0], ext)])
    both, *_ = acct._guard(prep, safe, 0.25, [(fr["BTC"].index[0], ext), (t_switch, safe)])
    before = fr["BTC"].index < t_switch
    assert np.allclose(both["BTC"][before].values, only_ext["BTC"][before].values)
    assert (only_ext["BTC"][before] < 1).any()             # Maximum Growth's heat cap was cutting


def test_overlay_weight_is_the_accounts_share():
    fr = frames(k=4, common=0.95)
    sig = {c: pd.Series(1.0, index=df.index) for c, df in fr.items()}
    lim = G.limits_for("extreme")
    four = P.overlay(fr, sig, PROFILES["extreme"], lim).mult.values
    of_twenty = P.overlay(fr, sig, PROFILES["extreme"], lim, weight=1 / 20).mult.values
    assert (of_twenty >= four - 1e-12).all() and (of_twenty > four).any()  # 4 of 20 coins: less heat, less cut

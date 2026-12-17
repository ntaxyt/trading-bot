import json
import numpy as np
import pandas as pd
import pytest

from tradingbot import aitrader, copilot, intraday as I, safeio, settings as S, updater


def synth(n=9000, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01", periods=n, freq="15min", tz="UTC")
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.001, "low": np.minimum(o, c) * 0.999,
                         "close": c, "volume": rng.uniform(50, 150, n)}, index=idx)


# ---- crash-proof files
def test_safeio_roundtrip_and_backup(tmp_path):
    p = tmp_path / "a.json"
    safeio.write_json(p, {"x": 1})
    safeio.write_json(p, {"x": 2})
    assert safeio.read_json(p, None) == {"x": 2}
    assert json.loads((tmp_path / "a.json.bak").read_text()) == {"x": 1}


def test_safeio_damaged_file_restored_from_backup(tmp_path):
    p = tmp_path / "a.json"
    safeio.write_json(p, {"x": 1})
    safeio.write_json(p, {"x": 2})
    p.write_text('{"x": 2, "bro')  # simulated crash mid-write
    assert safeio.read_json(p, None) == {"x": 1}
    assert (tmp_path / "a.json.damaged").exists()
    assert any("restored" in r for r in safeio.repairs(clear=True))


def test_safeio_damaged_without_backup_gives_default(tmp_path):
    p = tmp_path / "b.json"
    p.write_text("not json")
    assert safeio.read_json(p, {"d": 1}) == {"d": 1}


def test_settings_restore_from_daily_backup(tmp_path):
    f = tmp_path / "settings.toml"
    s = S.defaults(); s["max_money"] = 321.0
    S.save(s, f)
    S.save(s, f)  # second save snapshots the first
    f.write_text("\x00\x00 garbage ===")
    assert S.load(f)["max_money"] == 321.0


# ---- updater
def test_updater_friendly_errors():
    assert "Wi-Fi" in updater.friendly_error("<urlopen error [Errno 8] nodename nor servname provided>")
    assert "limiting" in updater.friendly_error("HTTP Error 429")
    assert "connection_error" not in updater.friendly_error("connection_error")


# ---- lab
def test_features_have_no_lookahead():
    df = synth()
    full = I.features(df)
    cut = I.features(df.iloc[:6000])
    a, b = full.iloc[:6000].fillna(-9), cut.fillna(-9)
    assert np.allclose(a.values, b.values)


def test_backtest_charges_costs_and_fills_next_bar():
    df = synth(500)
    tgt = pd.Series(0.0, index=df.index)
    tgt.iloc[100:200] = 1.0
    free = I.backtest(df, tgt, I.Config(fee=0, slippage=0))
    paid = I.backtest(df, tgt, I.Config())
    assert paid.equity.iloc[-1] < free.equity.iloc[-1]
    assert free.position.iloc[100] == 0 and free.position.iloc[101] == 1  # decided at close, held from next bar


def test_walk_forward_never_uses_future_labels():
    df = synth(12000)
    cfg = I.Config(min_train_days=40, retrain_days=20)
    p = I.walk_forward_probability(df, None, cfg)
    p2 = I.walk_forward_probability(df.iloc[:9000], None, cfg)
    both = p.iloc[:8900].dropna().index.intersection(p2.dropna().index)
    assert len(both) > 500
    assert np.allclose(p[both].values, p2[both].values)  # adding future data changes no past prediction


def test_target_position_min_hold():
    df = synth(600)
    prob = pd.Series(np.tile([0.7, 0.3], 300), index=df.index)  # flips every bar
    tgt = I.target_position(prob, df, I.Config(min_hold=16))
    changes = (tgt.diff().abs() > 1e-9).sum()
    assert changes < 600 / 16 + 5


# ---- verdict gate
def test_gate_blocks_losing_ai():
    rep = {"headline": {"BTC": {"taker": {"sharpe": -4.4, "per_year": -0.8}, "taker2x": {"sharpe": -10, "per_year": -0.97}}}}
    assert aitrader.verdict(rep)["passed"] is False
    good = {"headline": {"BTC": {"taker": {"sharpe": 1.4, "per_year": 0.3}, "taker2x": {"sharpe": 0.8, "per_year": 0.1}}}}
    assert aitrader.verdict(good)["passed"] is True
    assert aitrader.verdict({})["passed"] is False


def test_shipped_lab_report_says_not_ready():
    rep = aitrader.lab_report()
    assert rep and aitrader.verdict(rep)["passed"] is False


# ---- AI paper trader (fake data, no network)
def test_ai_paper_step(tmp_path):
    frames = {"BTC": synth(12000, 1), "ETH": synth(12000, 2)}
    news = lambda: {"mood": "normal", "size_mult": 1.0, "reasons": [], "headlines": []}
    ai = aitrader.AIPaper(data_fn=lambda c: frames[c], state_path=tmp_path / "ai.json", news_fn=news)
    ai.step(["BTC", "ETH"], force=True)
    assert ai.state == "ok", ai.error
    v = ai.view["coins"]["ETH"]
    assert 0 <= v["prob_up"] <= 1 and v["lean"] in ("long", "short", "wait") and len(v["why"]) == 5
    assert (tmp_path / "ai.json").exists()
    assert ai.status()["paper_only"] is True


def test_ai_paper_stand_aside_keeps_flat(tmp_path):
    frames = {"BTC": synth(12000, 3)}
    news = lambda: {"mood": "stand_aside", "size_mult": 0.0, "reasons": ["x"], "headlines": []}
    ai = aitrader.AIPaper(data_fn=lambda c: frames[c], state_path=tmp_path / "ai.json", news_fn=news)
    ai.step(["BTC"], force=True)
    assert ai.view["coins"]["BTC"]["pos"] == 0


# ---- news co-pilot
RSS = """<rss><channel><item><title>Exchange hacked, $200M stolen</title></item>
<item><title>Bitcoin ETF approved in new market</title></item></channel></rss>"""


def test_copilot_parse_and_judge():
    heads = copilot.parse_feed(RSS, "X")
    assert len(heads) == 2
    j = copilot.judge(50, heads)
    assert j["mood"] == "careful" and j["size_mult"] == 0.5
    assert copilot.judge(5, heads)["mood"] == "stand_aside"
    assert copilot.judge(50, [])["mood"] == "normal"
    assert copilot.parse_feed("<<broken", "X") == []

import json

import numpy as np
import pandas as pd

from tradingbot import settings as S
from tradingbot import tune as T


def test_filter_skips_weak_signals():
    sig = pd.Series([0.1, -0.2, 0.5, -0.9, 0.0])
    assert list(T.filtered(sig, 0.3)) == [0.0, 0.0, 0.5, -0.9, 0.0]
    assert T.filtered(sig, 0.0).equals(sig)


def test_score_prefers_smoother_growth():
    idx = pd.date_range("2022-01-01", periods=2000, freq="4h", tz="UTC")
    rng = np.random.default_rng(1)
    calm = pd.Series(0.0004 + rng.normal(0, 0.002, len(idx)), idx)
    wild = pd.Series(0.0004 + rng.normal(0, 0.02, len(idx)), idx)
    assert T._score(calm) > T._score(wild)


def _write(tmp_path, monkeypatch, accepted):
    f = tmp_path / "tuned.json"
    f.write_text(json.dumps({"profiles": {"aggressive": {
        "accepted": accepted, "use": {"stop_vol_mult": 2.5, "rebalance_band": 0.5, "min_signal": 0.15}}}}))
    monkeypatch.setattr(T, "TUNED_FILE", f)


def test_only_accepted_settings_are_used(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, accepted=False)
    s = {**S.defaults(), "mode": "aggressive", "auto_tune": True}
    assert S.tuned_for(s) is None
    assert S.profile_from(s).stop_vol_mult == 1.5
    _write(tmp_path, monkeypatch, accepted=True)
    p = S.profile_from(s)
    assert (p.stop_vol_mult, p.rebalance_band) == (2.5, 0.5)
    assert S.signal_filter(s) == 0.15


def test_risk_budget_never_changes(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, accepted=True)
    s = {**S.defaults(), "mode": "aggressive", "auto_tune": True}
    base = S.profile_from({**s, "auto_tune": False})
    p = S.profile_from(s)
    assert (p.risk_per_trade, p.max_leverage, p.daily_loss_limit) == \
           (base.risk_per_trade, base.max_leverage, base.daily_loss_limit)


def test_off_switch_and_history_snapshots(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, accepted=True)
    s = {**S.defaults(), "mode": "aggressive"}
    assert S.profile_from({**s, "auto_tune": False}).stop_vol_mult == 1.5
    # an old simulated-account snapshot with no tuning stays untuned
    assert S.profile_from({**s, "auto_tune": True, "tuned": None}).stop_vol_mult == 1.5

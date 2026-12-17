import pytest

from tradingbot import settings as S
from tradingbot.engine import PROFILES


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "CUSTOM_FILE", tmp_path / "profiles.json")
    sp = tmp_path / "settings.toml"
    S.save(S.load(sp), sp)
    return sp


def test_edit_applies_and_reset_restores(files):
    S.apply_profile("growth", files)
    msg = S.set_custom("growth", {"risk_per_trade": 0.03, "max_leverage": 3}, settings_path=files)
    assert msg.startswith("✓")
    p = S.profile_from({**S.load(files), "tuned": None})
    assert p.risk_per_trade == 0.03 and p.max_leverage == 3
    S.set_custom("growth", {}, settings_path=files)
    p = S.profile_from({**S.load(files), "tuned": None})
    assert p.risk_per_trade == PROFILES["aggressive"].risk_per_trade


def test_limits_and_spot_leverage(files):
    with pytest.raises(ValueError):
        S.set_custom("growth", {"risk_per_trade": 0.5}, settings_path=files)
    with pytest.raises(ValueError):
        S.set_custom("conservative", {"max_leverage": 2}, settings_path=files)
    with pytest.raises(ValueError):
        S.set_custom("growth", {"fee": 0}, settings_path=files)


def test_active_daily_cap_follows_edit(files):
    S.apply_profile("standard", files)
    S.set_custom("standard", {"daily_loss_limit": 0.04}, settings_path=files)
    assert S.load(files)["daily_max_loss"] == 4.0
    S.apply_profile("growth", files)
    S.apply_profile("standard", files)
    assert S.load(files)["daily_max_loss"] == 4.0


def test_custom_beats_tuner_and_card_shows_it(files):
    S.set_custom("extreme", {"stop_vol_mult": 2.0}, settings_path=files)
    p = S.profile_from({**S.load(files), "mode": "extreme",
                        "tuned": {"stop_vol_mult": 3.5, "rebalance_band": 0.3, "min_signal": 0}})
    assert p.stop_vol_mult == 2.0 and p.rebalance_band == 0.3
    c = S.profile_card("extreme")
    assert c["custom"] and c["stop_vol_mult"] == 2.0 and c["defaults"]["stop_vol_mult"] == 1.5


def test_history_snapshot_without_custom_uses_defaults(files):
    S.set_custom("growth", {"risk_per_trade": 0.03}, settings_path=files)
    p = S.profile_from({**S.load(files), "mode": "aggressive", "tuned": None, "custom": None})
    assert p.risk_per_trade == PROFILES["aggressive"].risk_per_trade


def test_check_value_does_not_save(files):
    before = S.load(files)["max_money"]
    assert S.check_value("max_money", "500") == 500.0
    assert S.load(files)["max_money"] == before

import pytest

from tradingbot import settings as S


def test_set_and_load_roundtrip(tmp_path):
    f = tmp_path / "s.toml"
    S.save(S.defaults(), f)
    S.set_value("target", "2%", f)
    S.set_value("daily_loss", "3", f)
    S.set_value("coins", ["btc", "sol"], f)
    S.set_value("mode", "aggressive", f)
    s = S.load(f)
    assert s["profit_target"] == 2 and s["daily_max_loss"] == 3
    assert s["coins"] == ["BTC", "SOL"] and s["mode"] == "aggressive"
    p = S.profile_from(s)
    assert p.daily_profit_target == 0.02 and p.daily_loss_limit == 0.03
    assert p.max_leverage == 5


def test_rejects_bad_values(tmp_path):
    f = tmp_path / "s.toml"
    with pytest.raises(ValueError):
        S.set_value("mode", "yolo", f)
    with pytest.raises(ValueError):
        S.set_value("daily_max_loss", "200", f)
    with pytest.raises(ValueError):
        S.set_value("nonsense", "1", f)

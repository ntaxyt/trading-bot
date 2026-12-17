import pandas as pd
import pytest

from tradingbot import journal as J


def _day(tmp_path, pct, trades=0, character="trending", events=()):
    d = J.new_day("2026-12-10")
    d["paper"] = {"start": 1000, "end": 1000 * (1 + pct), "pnl": 1000 * pct, "pnl_pct": pct}
    d["trades"] = [{"action": "opened", "side": "long", "coin": "BTC"}] * trades
    d["market"] = {"BTC": {"character": character}, "ETH": {"character": character}}
    d["events"] = [{"time": "t", "text": e} for e in events]
    J.save_day(d, tmp_path)
    return d


def test_rating_saved_and_listed(tmp_path):
    _day(tmp_path, 0.01)
    now = pd.Timestamp("2026-12-12", tz="UTC")
    J.set_rating("2026-12-10", 4, "  good discipline ", base=tmp_path, now=now)
    d = J.load_day("2026-12-10", tmp_path)
    assert d["rating"]["stars"] == 4 and d["rating"]["note"] == "good discipline"
    row = J.list_days(tmp_path)[0]
    assert row["stars"] == 4 and 1 <= row["bot_stars"] <= 5
    J.set_rating("2026-12-10", 0, base=tmp_path, now=now)
    assert "rating" not in J.load_day("2026-12-10", tmp_path)


@pytest.mark.parametrize("bad", [("2026-13-40", 3), ("../x", 3), ("2026-12-10", 6), ("2026-12-10", "x"), ("2030-01-01", 3)])
def test_rating_rejects_bad_input(tmp_path, bad):
    with pytest.raises(ValueError):
        J.set_rating(bad[0], bad[1], base=tmp_path, now=pd.Timestamp("2026-12-12", tz="UTC"))


def test_bot_opinion(tmp_path):
    assert J.opinion(_day(tmp_path, 0.04))["stars"] == 5
    assert J.opinion(_day(tmp_path, -0.04))["stars"] == 1
    calm = J.opinion(_day(tmp_path, 0.0, character="choppy"))
    assert calm["stars"] == 4 and any("patient" in p for p in calm["points"])
    busy = J.opinion(_day(tmp_path, 0.0, trades=9))
    assert busy["stars"] <= 3 and any("Busy" in p for p in busy["points"])
    assert J.opinion(J.new_day("2026-12-01"))["stars"] == 3

import pandas as pd

from tradingbot import journal as J

T0 = pd.Timestamp("2026-12-10 08:00", tz="UTC")


def snap(bal, pos=None, **kw):
    return {"paper_balance": bal, "positions": pos or {}, "settings": {"mode": "safe"},
            "market": {"BTC": {"trend": "up", "character": "trending", "volatility": "normal", "signal": 1}}, **kw}


def test_day_pnl_trades_and_outline(tmp_path):
    J.record(snap(1000), tmp_path, T0)
    J.record(snap(1010, {"BTC": {"side": "long", "entry": 100, "stop": 95, "label": "LOW"}}), tmp_path, T0 + pd.Timedelta(hours=4))
    d = J.record(snap(1025, {}, prices={"BTC": 104}), tmp_path, T0 + pd.Timedelta(hours=8))
    assert d["paper"]["start"] == 1000 and d["paper"]["end"] == 1025 and d["paper"]["pnl"] == 25
    assert [t["action"] for t in d["trades"]] == ["opened", "closed"]
    lines = J.outline(d)
    assert lines[0].startswith("Paper: Green day, +25.00 USDT (+2.50%)")
    assert "opened a LONG on BTC" in lines[1] and "trending" in lines[2]


def test_next_day_starts_from_yesterdays_close(tmp_path):
    J.record(snap(1000), tmp_path, T0)
    J.record(snap(990), tmp_path, T0 + pd.Timedelta(hours=8))
    d = J.record(snap(1001), tmp_path, T0 + pd.Timedelta(days=1))
    assert d["paper"]["start"] == 990 and d["paper"]["pnl"] == 11
    days = J.list_days(tmp_path)
    assert [x["date"] for x in days] == ["2026-12-11", "2026-12-10"]
    assert days[1]["outline"].startswith("Paper: Red day, -10.00")


def test_events_and_backfill(tmp_path):
    J.add_event("Achievement unlocked: Paper Trail", tmp_path, T0, kind="achievement")
    J.add_event("Achievement unlocked: Paper Trail", tmp_path, T0, kind="achievement")  # no duplicates
    assert len(J.load_day("2026-12-10", tmp_path)["events"]) == 1
    log = tmp_path / "log.csv"
    pd.DataFrame({"time": ["2026-12-01T10:00:00+00:00", "2026-12-01T20:00:00+00:00", "2026-12-02T10:00:00+00:00"],
                  "balance": [1000, 1020, 1015]}).to_csv(log, index=False)
    J.backfill_from_log(log, 1000, tmp_path)
    assert J.load_day("2026-12-01", tmp_path)["paper"]["pnl"] == 20
    assert J.load_day("2026-12-02", tmp_path)["paper"]["start"] == 1020

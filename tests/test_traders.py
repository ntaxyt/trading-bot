import pytest

from tradingbot import copytrade, settings as S
from tradingbot.broker import FakeBroker
from tradingbot.live_trader import LiveTrader
from tradingbot.traders import bot_estimate, drawdown_from_portfolio, fill_stats, positions, top_traders

RAW = {"leaderboardRows": [
    {"ethAddress": "0xa", "accountValue": "500000", "displayName": "Alice",
     "windowPerformances": [["day", {"pnl": "1", "roi": "0.01", "vlm": "1"}],
                            ["month", {"pnl": "50000", "roi": "0.10", "vlm": "1"}],
                            ["allTime", {"pnl": "90000", "roi": "0.5", "vlm": "1"}]]},
    {"ethAddress": "0xb", "accountValue": "900", "displayName": None,
     "windowPerformances": [["month", {"pnl": "900", "roi": "9.0", "vlm": "1"}],
                            ["allTime", {"pnl": "100", "roi": "0.1", "vlm": "1"}]]},
    {"ethAddress": "0xc", "accountValue": "300000",
     "windowPerformances": [["month", {"pnl": "1", "roi": "0.3", "vlm": "1"}],
                            ["allTime", {"pnl": "-5", "roi": "-0.1", "vlm": "1"}]]}]}


def test_top_traders_filters_small_and_losing_accounts():
    t = top_traders(raw=RAW)
    assert [x["address"] for x in t] == ["0xa"]


def fills_bot(n=500):
    return [{"time": 1_700_000_000_000 + i * 60_000, "sz": "0.01", "crossed": False,
             "side": "B" if i % 2 else "A", "coin": "BTC", "closedPnl": "1" if i % 3 else "0"} for i in range(n)]


def fills_human():
    import random
    random.seed(1)
    t, out = 1_700_000_000_000, []
    for i in range(40):
        t += random.randint(2, 30) * 3_600_000
        out.append({"time": t, "sz": str(random.random()), "crossed": True,
                    "side": random.choice("AB"), "coin": "ETH",
                    "closedPnl": str(random.uniform(-50, 80))})
    return out


def test_bot_estimate():
    assert bot_estimate(fills_bot())["label"] == "Likely bot"
    assert bot_estimate(fills_human())["label"] == "Likely human"
    assert bot_estimate(fills_bot(5))["score"] is None


def test_fill_stats_and_drawdown():
    st = fill_stats(fills_human())
    assert 0 <= st["win_rate"] <= 1 and st["trades_per_day"] > 0
    port = [["allTime", {"pnlHistory": [[0, "0"], [1, "100"], [2, "40"], [3, "120"]],
                         "accountValueHistory": [[0, "1000"], [1, "1100"], [2, "1040"], [3, "1120"]]}]]
    dd = drawdown_from_portfolio(port)
    assert dd == pytest.approx(-60 / 1100, rel=1e-6)


def test_positions_parse():
    st = {"marginSummary": {"accountValue": "1000"},
          "assetPositions": [{"position": {"coin": "SOL", "szi": "-10", "entryPx": "100",
                                           "positionValue": "1000", "unrealizedPnl": "5", "liquidationPx": "150"}}]}
    p = positions("0x", st)
    assert p["positions"][0]["side"] == "short" and p["total_leverage"] == 1.0


def test_copier_mirrors_only_new_trades_and_skips_bot_coins(tmp_path):
    sp = tmp_path / "s.toml"
    s = S.defaults()
    s.update(coins=["BTC"], max_money=1000.0, mode="balanced")
    S.save(s, sp)
    S.set_value("live_enabled", "true", sp, confirmed=True)
    broker = FakeBroker({"BTC": 100.0, "SOL": 10.0}, cash=1000.0)
    lt = LiveTrader(broker_factory=lambda s, m: broker, data_fn=None, signal_fn=None,
                    notify=lambda m: None, state_dir=tmp_path / "live", settings_path=sp)
    lt.monitor()
    trader = {"p": {"account_value": 1000, "positions": [{"coin": "SOL", "value": 500}]}}
    cfg = tmp_path / "copy.json"
    copytrade.save({"0xa": {"enabled": True, "allocation_pct": 10, "name": "A"}}, cfg)
    c = copytrade.Copier(lt, cfg, positions_fn=lambda a: trader["p"])
    c.step()
    assert broker.position("SOL") == 0           # existing trade not copied
    trader["p"] = {"account_value": 1000, "positions": [{"coin": "SOL", "value": 1000},
                                                        {"coin": "BTC", "value": 1000}]}
    c.step()
    assert broker.position("SOL") == pytest.approx(1.0 * 100 / 10)  # 1x of 100 USDT allocation
    assert broker.position("BTC") == 0           # bot's own coin: skipped
    assert "SOL" in broker.stops
    broker.cash -= 400                           # big loss -> kill switch closes copied trades too
    lt.monitor()
    assert broker.position("SOL") == 0

import json

import pytest

from tradingbot import manual as M
from tradingbot import trades as TR
from tradingbot.broker import FakeBroker


def test_paper_wallet_buy_sell_stop(tmp_path):
    f = tmp_path / "manual.json"
    prices = {"SOL": 100.0}
    pf = lambda c: prices[c]  # noqa: E731
    M.paper_buy("SOL", 200, stop_pct=10, price_fn=pf, path=f)
    w = M.load_paper(f)
    assert w["cash"] == 800 and abs(w["holdings"]["SOL"]["stop"] - 90) < 1e-9
    with pytest.raises(ValueError):
        M.paper_buy("SOL", 5000, price_fn=pf, path=f)
    prices["SOL"] = 120.0
    t = M.paper_sell("SOL", 0.5, price_fn=pf, path=f, journal_base=tmp_path)
    assert t["pnl"] > 0 and M.load_paper(f)["holdings"]["SOL"]["qty"] > 0
    prices["SOL"] = 80.0
    assert M.check_paper_stops(price_fn=pf, path=f)
    w = M.load_paper(f)
    assert "SOL" not in w["holdings"] and w["trades"][-1]["exit_reason"] == "Stop loss hit"
    book = M.paper_trades(price_fn=pf, path=f)
    assert all(t["sleeve"] == "you" for t in book)
    assert M.cumulative(book)[-1]["total"] == round(sum(t["pnl"] for t in book), 2)


def test_tips():
    t = M.tips("PEPE", 500, 1000, stop_pct=None, change24=0.4, bot_lean=-0.6, trades_today=6, last_loss_minutes=10)
    text = " ".join(x["text"] for x in t)
    for word in ("50%", "stop loss", "pump", "DOWN", "trade #7", "revenge"):
        assert word in text
    calm = M.tips("BTC", 50, 1000, stop_pct=5, change24=0.01, bot_lean=0.5)
    assert all(x["level"] == "info" for x in calm)


class FakeLT:
    def __init__(self, tmp):
        self.broker = FakeBroker({"BTC": 100.0, "ETH": 10.0}, cash=1000, market="spot")
        self.st = {"coins": {}, "killed": False, "halt_day": ""}
        self.dir = tmp
        self.msgs = []

    def settings(self):
        return {"live_enabled": True, "coins": ["BTC"], "max_money": 1000}

    def log_order(self, coin, qty, price, reason):
        f = self.dir / "orders.csv"
        new = not f.exists()
        with open(f, "a") as fh:
            if new:
                fh.write("time_utc,coin,qty,price,reason\n")
            fh.write(f"2026-12-12T10:0{len(self.msgs)}:00+00:00,{coin},{qty},{price},{reason}\n")
        self.msgs.append(reason)

    def save(self):
        pass

    def notify(self, m):
        pass


def test_real_manual_trades_and_sleeves(tmp_path):
    lt = FakeLT(tmp_path)
    lt.st["coins"]["BTC"] = {"dir": 1, "entry": 100}  # the bot holds BTC
    with pytest.raises(ValueError):
        M.real_buy(lt, "BTC", 100)
    M.real_buy(lt, "ETH", 100, stop_pct=5)
    assert lt.broker.position("ETH") == 10 and lt.broker.stops["ETH"][1] == 9.5
    lt.broker.prices["ETH"] = 12.0
    M.real_sell(lt, "ETH")
    lt.log_order("BTC", 1, 100, "enter")
    lt.log_order("SOL", 2, 50, "copy abcdef12")
    book = TR.from_orders(tmp_path / "orders.csv", {}, [{"coin": "BTC", "qty": 1, "price": 110},
                                                       {"coin": "SOL", "qty": 2, "price": 55}], {"abcdef12": "Whale"})
    by = {t["sleeve"]: t for t in book}
    assert by["you"]["pnl"] == 20 and not by["you"]["open"]
    assert by["bot"]["open"] and by["bot"]["pnl"] == 10
    assert by["copy:abcdef12"]["pnl"] == 10 and "Whale" in by["copy:abcdef12"]["why"]
    lt.st["halt_day"] = __import__("pandas").Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
    with pytest.raises(ValueError):
        M.real_buy(lt, "ETH", 10)

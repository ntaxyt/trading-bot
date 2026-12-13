from tradingbot import market as MK


class FakeEx:
    def fetch_ohlcv(self, m, tf, limit=200):
        assert m == "DOGE/USDT"
        return [[1_700_000_000_000 + i * 3_600_000, 1, 2, 0.5, 1.5, 10] for i in range(5)]

    def fetch_ticker(self, m):
        return {"last": 1.5, "percentage": 2.0, "high": 2, "low": 0.5, "quoteVolume": 1e6, "bid": 1.49, "ask": 1.51}

    def fetch_order_book(self, m, limit=10):
        return {"bids": [[1.49, 3]], "asks": [[1.51, 2]]}

    def fetch_trades(self, m, limit=40):
        return [{"timestamp": 2, "side": "buy", "price": 1.5, "amount": 3}, {"timestamp": 5, "side": "sell", "price": 1.4, "amount": 1}]


class Broken:
    def __getattr__(self, k):
        raise ConnectionError("blocked")


def test_clean():
    assert MK.clean("btcusdt") == "BTC" and MK.clean(" eth/usdt ") == "ETH" and MK.clean("doge") == "DOGE"


def test_view_falls_back_to_next_exchange(monkeypatch):
    MK._cache.clear(); MK._source.clear()
    monkeypatch.setattr(MK, "_sources", lambda: ["binance", "bybit"])
    monkeypatch.setattr(MK, "_ex", lambda n: Broken() if n == "binance" else FakeEx())
    v = MK.view("dogeusdt", "1h")
    assert v["coin"] == "DOGE" and v["source"] == "bybit" and len(v["candles"]) == 5
    assert v["ticker"]["last"] == 1.5 and v["book"]["bids"] == [[1.49, 3.0]]
    assert [t["t"] for t in v["trades"]] == [5, 2]      # newest first
    assert "error" not in v


def test_view_reports_errors(monkeypatch):
    MK._cache.clear(); MK._source.clear()
    monkeypatch.setattr(MK, "_sources", lambda: ["binance"])
    monkeypatch.setattr(MK, "_ex", lambda n: Broken())
    v = MK.view("XYZ", "bad-tf")
    assert v["tf"] == "1h" and "error" in v and "candles" not in v

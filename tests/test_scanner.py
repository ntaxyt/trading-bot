import numpy as np
import pandas as pd

from tradingbot import scanner


def _daily(trend):
    idx = pd.date_range("2026-01-01", periods=220, freq="1D", tz="UTC")
    p = 100 * np.exp(np.cumsum(np.full(220, trend) + np.random.default_rng(1).normal(0, 0.01, 220)))
    return pd.DataFrame({"open": p, "high": p * 1.01, "low": p * 0.99, "close": p, "volume": 1.0}, index=idx)


def test_trend_score_direction():
    assert scanner.trend_score(_daily(0.01))["score"] == 1.0
    assert scanner.trend_score(_daily(-0.01))["score"] == -1.0


def test_merge_combines_exchanges_and_gecko():
    per_ex = {"bybit": {"SOL": {"price": 100, "volume_usd": 5e7, "change24": 0.02, "pair": "SOL/USDT"},
                        "USDC": {"price": 1, "volume_usd": 9e9, "change24": 0, "pair": "USDC/USDT"}},
              "okx": {"SOL": {"price": 102, "volume_usd": 3e7, "change24": 0.03, "pair": "SOL/USDT"},
                      "XYZ": {"price": 1, "volume_usd": 1e5, "change24": 0.5, "pair": "XYZ/USDT"}}}
    gecko = {"SOL": {"name": "Solana", "rank": 5, "market_cap": 5e10, "price": 101, "change24": 0.02,
                     "change7d": 0.1, "change30d": 0.2, "image": "", "gecko_id": "solana"},
             "PEPE": {"name": "Pepe", "rank": 30, "market_cap": 4e9, "price": 1e-5, "change24": 0.1,
                      "change7d": 0, "change30d": 0, "image": "", "gecko_id": "pepe"}}
    c = scanner.merge(per_ex, gecko)
    assert "USDC" not in c  # stablecoins are not "coins to buy"
    assert c["SOL"]["volume_usd"] == 8e7 and c["SOL"]["price"] == 101 and c["SOL"]["on_bybit"]
    assert c["SOL"]["name"] == "Solana" and c["SOL"]["change24"] == 0.02  # from the busiest exchange
    assert not c["XYZ"]["on_bybit"] and c["PEPE"]["exchanges"] == {}


def test_search_and_views():
    s = scanner.Scanner.__new__(scanner.Scanner)
    import threading
    s.lock, s.state, s.progress, s.updated = threading.Lock(), "done", "", "x"
    s.coins = {"SOL": {"symbol": "SOL", "name": "Solana", "volume_usd": 8e7, "on_bybit": True, "score": 0.8},
               "DOGE": {"symbol": "DOGE", "name": "Dogecoin", "volume_usd": 9e7, "on_bybit": True, "score": -0.6},
               "XYZ": {"symbol": "XYZ", "name": "Xyz", "volume_usd": 1e5, "on_bybit": False, "score": None}}
    assert [c["symbol"] for c in s.search("dog")["coins"]] == ["DOGE"]
    assert [c["symbol"] for c in s.search(view="buy")["coins"]] == ["SOL"]
    assert [c["symbol"] for c in s.search(sort="score")["coins"]] == ["SOL", "DOGE", "XYZ"]
    assert s.search(view="bybit")["total"] == 2


def test_small_coin_warning_and_risk():
    v, note = scanner.verdict(0.8, {"market_cap": 2e8})
    assert v == "Strong uptrend" and "small coin" in note
    v, note = scanner.verdict(0.8, {"market_cap": 5e10})
    assert note == "Worth a look"
    assert scanner.risk_label(0.4) == "LOW" and scanner.risk_label(2.0) == "VERY HIGH"

import numpy as np
import pandas as pd
import pytest

from tradingbot import live, net


def _fake_candles(since, n=None):
    end = pd.Timestamp.now(tz="UTC").floor("4h")
    idx = pd.date_range(since.ceil("4h"), end, freq="4h", tz="UTC")
    p = 100 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.01, len(idx))))
    return pd.DataFrame({"open": p, "high": p * 1.01, "low": p * 0.99, "close": p, "volume": 1.0},
                        index=idx.rename("time"))


def test_falls_back_to_next_exchange_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "DATA_DIR", tmp_path)
    calls = []

    def fake(symbol, since, name, interval="4h"):
        calls.append(name)
        if name == "binance":
            raise ConnectionError("blocked")
        return _fake_candles(since)

    monkeypatch.setattr(live, "recent_candles", fake)
    df = live.current_market("BTCUSDT", "binance")
    assert calls[:2] == ["binance", "bybit"]
    assert len(df) > 6 * 1100 and "funding" in df
    assert df.index[-1] + pd.Timedelta(hours=4) <= pd.Timestamp.now(tz="UTC")  # only closed candles
    assert (tmp_path / "api_BTCUSDT_4h.csv").exists()

    # Second start: only the newest candles are requested.
    seen = []
    monkeypatch.setattr(live, "recent_candles",
                        lambda s, since, name, interval="4h": seen.append(since) or _fake_candles(since))
    df2 = live.current_market("BTCUSDT", "binance")
    assert seen and seen[0] > pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=2)
    assert len(df2) >= len(df) - 1


def test_keeps_working_offline_with_saved_data(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "DATA_DIR", tmp_path)
    monkeypatch.setattr(live, "recent_candles", lambda s, since, n, interval="4h": _fake_candles(since))
    live.current_market("ETHUSDT")

    def down(*a, **k):
        raise ConnectionError("no internet")

    monkeypatch.setattr(live, "recent_candles", down)
    assert len(live.current_market("ETHUSDT")) > 1000


def test_clear_error_when_nothing_works(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "DATA_DIR", tmp_path)
    monkeypatch.setattr(live, "recent_candles", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("x")))
    with pytest.raises(RuntimeError, match="internet"):
        live.current_market("BTCUSDT")


def test_friendly_error_reasons():
    import ssl
    import urllib.error
    e = urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"))
    assert "certificate" in net.reason(e)
    assert "location" in net.reason(urllib.error.HTTPError("u", 451, "x", {}, None))


def test_uses_certifi_certificates():
    import certifi
    assert net._CTX.cert_store_stats()["x509_ca"] > 50
    assert certifi.where()


def test_exchange_disagreement_blocks_trading(tmp_path, monkeypatch):
    from tradingbot import live
    monkeypatch.setattr(live, "DATA_DIR", tmp_path)

    def fake(symbol, since, name="binance", interval="4h"):
        df = _fake_candles(since)
        if name != "binance":
            df = df.copy()
            df[["open", "high", "low", "close"]] *= 1.2
        return df
    monkeypatch.setattr(live, "recent_candles", fake)
    from tradingbot.datacheck import DataError
    with pytest.raises(DataError):
        live.current_market("BTCUSDT", "binance")

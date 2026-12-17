import pandas as pd
import pytest

from tradingbot import journal as J
from tradingbot import reality as R


@pytest.fixture
def results(tmp_path):
    p = tmp_path / "results.csv"
    pd.DataFrame([
        {"symbol": "BTCUSDT", "profile": "safe", "strategy": "trend_ensemble", "cagr": 0.10, "volatility": 0.085, "max_drawdown": -0.10},
        {"symbol": "ETHUSDT", "profile": "safe", "strategy": "trend_ensemble", "cagr": 0.09, "volatility": 0.086, "max_drawdown": -0.10},
        {"symbol": "BTCUSDT", "profile": "safe", "strategy": "buy_hold", "cagr": 0.5, "volatility": 0.5, "max_drawdown": -0.7},
    ]).to_csv(p, index=False)
    return p


def fill(base, rets, account="paper"):
    bal = 1000.0
    for i, r in enumerate(rets):
        d = J.new_day((pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)).strftime("%Y-%m-%d"))
        d[account] = {"start": bal, "end": bal * (1 + r)}
        bal *= 1 + r
        J.save_day(d, base)


def test_expected_uses_only_trend_ensemble_and_user_coins(results):
    e = R.expected("safe", ["BTC"], results)
    assert e["coins"] == ["BTC"] and e["cagr"] == pytest.approx(0.10)


def test_too_early(tmp_path, results):
    fill(tmp_path, [0.001] * 5)
    c = R.check("paper", "safe", ["BTC"], tmp_path, results)
    assert c["verdict"] == "early" and c["days"] == 5


def test_on_track(tmp_path, results):
    fill(tmp_path, [0.0003] * 30)
    assert R.check("paper", "safe", ["BTC"], tmp_path, results)["verdict"] == "ontrack"


def test_clearly_behind_when_steady_losses(tmp_path, results):
    fill(tmp_path, [-0.004] * 30)
    c = R.check("paper", "safe", ["BTC"], tmp_path, results)
    assert c["verdict"] == "worse" and c["z"] < -2


def test_drawdown_deeper_than_backtest_flags(tmp_path, results):
    fill(tmp_path, [0.001] * 20 + [-0.02] * 8)
    assert R.check("paper", "safe", ["BTC"], tmp_path, results)["verdict"] == "worse"


def test_no_data_and_missing_results(tmp_path, results):
    assert R.check("real", "safe", ["BTC"], tmp_path, results)["verdict"] == "early"
    assert R.check("paper", "safe", ["BTC"], tmp_path, tmp_path / "nope.csv")["verdict"] == "unknown"

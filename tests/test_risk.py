import numpy as np
import pandas as pd
import pytest

from tradingbot.engine import RiskProfile, simulate
from tradingbot.paper import _apply_pauses
from tradingbot.risk import open_trade_risk, rating
from tradingbot.telegram import parse_command
from tests.test_backtest import make_df


def test_open_trade_risk_matches_risk_per_trade():
    df = make_df(800, seed=4)
    prof = RiskProfile("r", market="futures", allow_short=True, max_leverage=5,
                       risk_per_trade=0.02, stop_vol_mult=2.0, fee=0, slippage=0)
    sig = pd.Series(0.0, index=df.index)
    sig.iloc[-3:] = 1.0  # fresh entry two bars before the end
    res = simulate(df, sig, prof, use_controls=False)
    money = res.equity.iloc[-1] * 1000
    tr = open_trade_risk("X", df, res, money, money, prof)
    assert tr.side == "long" and tr.stop > 0
    # loss to the stop from the CURRENT price, ~2% when price is near entry
    assert 0.5 < tr.at_risk_pct < 4.0


def test_rating_levels():
    assert rating(0.5, 1) == "LOW"
    assert rating(2, 1) == "MEDIUM"
    assert rating(4, 2) == "HIGH"
    assert rating(2, 10) == "VERY HIGH"


def test_pause_zeroes_signal_only_while_paused():
    idx = pd.date_range("2024-01-01", periods=10, freq="4h", tz="UTC")
    sig = pd.Series(1.0, index=idx)
    out = _apply_pauses(sig, [(idx[0], False), (idx[3], True), (idx[6], False)])
    assert list(out.values) == [1, 1, 1, 0, 0, 0, 1, 1, 1, 1]


def test_parse_telegram_command():
    assert parse_command("/set daily_max_loss 3") == ("set", ["daily_max_loss", "3"])
    assert parse_command("/pause@mybot") == ("pause", [])
    assert parse_command("hello") == (None, [])

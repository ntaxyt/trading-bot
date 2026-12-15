"""5m / 15m candles for the day-trading lab.

Reuses the Binance public-archive loader in `tradingbot.data` (same cache
folder, same cleaning), and attaches perpetual-futures funding so a position
held through a funding stamp pays or earns it like it would on Bybit.
"""
from __future__ import annotations

import pandas as pd

from ..data import attach_funding, load_funding, load_ohlcv

COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
TIMEFRAMES = ["5m", "15m"]
# 15m history was already cached from 2020 by the 15 Dec test; 5m files are
# ~3x bigger, so we start them later. The walk-forward test window is the same
# for both (see runner.OOS_START), so the results stay comparable.
START = {"5m": "2022-01", "15m": "2020-01"}


def load_intraday(symbol: str, interval: str, end: str | None = None,
                  start: str | None = None, funding: bool = True) -> pd.DataFrame:
    df = load_ohlcv(symbol, interval, start=start or START[interval], end=end)
    df = df[df["volume"] > 0]  # exchange outages leave zero-volume filler bars
    if not funding:
        return df
    try:
        fund = load_funding(symbol, start="2019-09", end=end)
    except RuntimeError:
        fund = None
    return attach_funding(df, fund)

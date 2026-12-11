"""Download and cache historical candles (OHLCV) from Binance's free public archive.

Source: https://data.binance.vision (monthly zip files, no API key needed).
We fetch through the S3 address that serves the same files.
"""
from __future__ import annotations

import io
import os
import time
import zipfile
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pandas as pd

BASE_URLS = [
    "https://data.binance.vision/data/spot/monthly/klines",
    # Same files, served straight from Binance's storage bucket.
    "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot/monthly/klines",
]
if os.environ.get("BINANCE_DATA_URL"):
    BASE_URLS.insert(0, os.environ["BINANCE_DATA_URL"])
COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore",
]
DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _months(start: str, end: str):
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    while (y, m) <= (ey, em):
        yield f"{y:04d}-{m:02d}"
        m += 1
        if m == 13:
            y, m = y + 1, 1


def _download_month(symbol: str, interval: str, month: str) -> pd.DataFrame | None:
    name = f"{symbol}-{interval}-{month}.zip"
    for attempt in range(4):
        for base in BASE_URLS:
            url = f"{base}/{symbol}/{interval}/{name}"
            try:
                with urlopen(url, timeout=60) as resp:
                    raw = resp.read()
                break
            except HTTPError as exc:
                if exc.code == 404:
                    return None  # month not published (before listing or not yet)
            except OSError:
                pass  # host unreachable or flaky: try next mirror
        else:
            time.sleep(2 ** attempt)
            continue
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            with zf.open(zf.namelist()[0]) as fh:
                df = pd.read_csv(fh, header=None)
        if not str(df.iloc[0, 0]).isdigit():  # some files carry a header row
            df = df.iloc[1:]
        df.columns = COLUMNS
        return df
    raise RuntimeError(f"Could not download {name} from any mirror")


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    ts = df["open_time"].astype("int64")
    # Binance switched spot files to microseconds in 2025; normalise to ms.
    ts = ts.where(ts < 10**14, ts // 1000)
    out = pd.DataFrame(
        {c: df[c].astype(float) for c in ["open", "high", "low", "close", "volume"]}
    )
    out.index = pd.to_datetime(ts.values, unit="ms", utc=True)
    out.index.name = "time"
    out = out[~out.index.duplicated()].sort_index()
    return out


def load_ohlcv(symbol: str = "BTCUSDT", interval: str = "4h",
               start: str = "2017-08", end: str | None = None,
               refresh: bool = False) -> pd.DataFrame:
    """Return candles indexed by bar OPEN time (UTC). Cached under data/."""
    if end is None:
        today = date.today()
        y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        end = f"{y:04d}-{m:02d}"  # last complete month
    DATA_DIR.mkdir(exist_ok=True)
    cache = DATA_DIR / f"{symbol}_{interval}_{start}_{end}.csv"
    if cache.exists() and not refresh:
        return pd.read_csv(cache, index_col=0, parse_dates=True)
    frames = [f for mo in _months(start, end)
              if (f := _download_month(symbol, interval, mo)) is not None]
    if not frames:
        raise RuntimeError(f"No data for {symbol} {interval}")
    df = _clean(pd.concat(frames, ignore_index=True))
    df.to_csv(cache)
    return df

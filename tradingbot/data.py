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

import pandas as pd

from .net import fetch, reason

BASE_URLS = [
    "https://data.binance.vision/data",
    # Same files, served straight from Binance's storage bucket.
    "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data",
]
if os.environ.get("BINANCE_DATA_URL"):
    BASE_URLS.insert(0, os.environ["BINANCE_DATA_URL"].rstrip("/"))

# Path inside the archive for each kind of file.
KINDS = {
    "spot": "spot/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{month}.zip",
    "futures": "futures/um/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{month}.zip",
    "funding": "futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip",
}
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


def _download_month(symbol: str, interval: str, month: str,
                    kind: str = "spot") -> pd.DataFrame | None:
    path = KINDS[kind].format(symbol=symbol, interval=interval, month=month)
    name = path.rsplit("/", 1)[-1]
    last_err = None
    for attempt in range(3):
        for base in BASE_URLS:
            url = f"{base}/{path}"
            try:
                raw = fetch(url, timeout=60)
                break
            except HTTPError as exc:
                if exc.code == 404:
                    return None  # month not published (before listing or not yet)
                last_err = exc
            except OSError as exc:
                last_err = exc  # host unreachable or flaky: try next mirror
        else:
            time.sleep(2 ** attempt)
            continue
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            with zf.open(zf.namelist()[0]) as fh:
                df = pd.read_csv(fh, header=None, dtype=str)
        if not str(df.iloc[0, 0]).isdigit():  # some files carry a header row
            df = df.iloc[1:]
        if kind == "funding":
            df = df.iloc[:, [0, 2]]
            df.columns = ["time", "funding_rate"]
        else:
            df = df.iloc[:, :12]
            df.columns = COLUMNS
        return df
    why = reason(last_err) if last_err else "unknown error"
    raise RuntimeError(f"Could not download {name}: {why}")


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


def _last_full_month() -> str:
    today = date.today()
    y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return f"{y:04d}-{m:02d}"


def _fetch(symbol, interval, start, end, kind, refresh):
    end = end or _last_full_month()
    DATA_DIR.mkdir(exist_ok=True)
    cache = DATA_DIR / f"{kind}_{symbol}_{interval}_{start}_{end}.csv"
    if cache.exists() and not refresh:
        return pd.read_csv(cache, index_col=0, parse_dates=True)
    frames = [f for mo in _months(start, end)
              if (f := _download_month(symbol, interval, mo, kind)) is not None]
    if not frames:
        raise RuntimeError(f"No {kind} data for {symbol}")
    raw = pd.concat(frames, ignore_index=True)
    if kind == "funding":
        ts = raw["time"].astype("int64")
        ts = ts.where(ts < 10**14, ts // 1000)
        df = pd.DataFrame({"funding_rate": raw["funding_rate"].astype(float).values},
                          index=pd.to_datetime(ts.values, unit="ms", utc=True))
        df.index.name = "time"
        df = df[~df.index.duplicated()].sort_index()
    else:
        df = _clean(raw)
    df.to_csv(cache)
    return df


def load_ohlcv(symbol: str = "BTCUSDT", interval: str = "4h",
               start: str = "2017-08", end: str | None = None,
               market: str = "spot", refresh: bool = False) -> pd.DataFrame:
    """Candles indexed by bar OPEN time (UTC). market = "spot" or "futures"
    (USDT perpetual futures). Cached under data/."""
    return _fetch(symbol, interval, start, end, market, refresh)


def load_funding(symbol: str = "BTCUSDT", start: str = "2019-09",
                 end: str | None = None, refresh: bool = False) -> pd.DataFrame:
    """Perpetual futures funding rates (paid every 8h, sometimes 4h)."""
    return _fetch(symbol, "8h", start, end, "funding", refresh)


BASELINE_FUNDING = 0.0001  # 0.01% per 8h: Binance's default rate


def attach_funding(df: pd.DataFrame, funding: pd.DataFrame | None) -> pd.DataFrame:
    """Add a `funding` column: total funding rate charged during each bar.
    A positive rate means longs pay shorts. Before real funding history
    exists we assume the exchange's default 0.01% every 8 hours."""
    out = df.copy()
    step_h = pd.Series(out.index).diff().median().total_seconds() / 3600
    baseline = BASELINE_FUNDING * step_h / 8
    if funding is None or funding.empty:
        out["funding"] = baseline
        return out
    edges = out.index.append(pd.DatetimeIndex([out.index[-1] + (out.index[-1] - out.index[-2])]))
    # Funding stamped exactly at a bar's open time belongs to the PREVIOUS bar
    # (the position held into that moment pays it).
    bins = pd.cut(funding.index, bins=edges, right=True, labels=out.index)
    out["funding"] = funding["funding_rate"].groupby(bins, observed=False).sum().reindex(out.index).fillna(0.0).values
    step = pd.Timedelta(hours=step_h)
    out.loc[out.index + step < funding.index[0], "funding"] = baseline
    return out

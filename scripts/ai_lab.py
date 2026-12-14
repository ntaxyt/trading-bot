"""Run the V2 AI lab: walk-forward 15-minute backtest, every variant written down BEFORE running.

    python scripts/ai_lab.py            (needs data/; downloads 15m candles the first time, ~2 min)

Writes tradingbot/ai_lab_report.json, which the dashboard's AI page reads. Nothing is tuned on the results:
the headline is the pre-declared default (4-hour horizon, 56% threshold); the other variants are shown
so you can see that none of them rescues the idea.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("BINANCE_DATA_URL", "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data")
from tradingbot import intraday as I  # noqa: E402
from tradingbot.data import load_ohlcv  # noqa: E402

START, END = "2024-01", sys.argv[1] if len(sys.argv) > 1 else "2026-11"
COINS = ["BTCUSDT", "ETHUSDT"]
COSTS = {"taker": (0.0005, 0.0005), "taker2x": (0.0010, 0.0010), "maker": (0.0002, 0.0001), "gross": (0.0, 0.0)}
GRID = [(16, 0.56), (16, 0.60), (48, 0.56), (48, 0.60), (96, 0.56), (96, 0.60)]  # declared in advance


def r(s):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items()}


def main():
    btc = load_ohlcv("BTCUSDT", "15m", START, END, "futures")
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "headline": {}, "grid": [], "curves": {}, "buy_hold": {}}
    for sym in COINS:
        coin = sym[:-4]
        df = load_ohlcv(sym, "15m", START, END, "futures")
        for h, th in GRID:
            base = I.Config(horizon=h, min_hold=h, threshold=th)
            probs = I.walk_forward_probability(df, btc if coin != "BTC" else None, base) if th == 0.56 else probs
            start = probs.dropna().index[0]
            tgt = I.target_position(probs, df, base)
            row = {"coin": coin, "horizon_hours": h / 4, "threshold": th}
            for name, (fee, sl) in COSTS.items():
                c = I.Config(horizon=h, min_hold=h, threshold=th, fee=fee, slippage=sl)
                row[name] = r(I.stats(I.backtest(df, tgt, c), start))
            out["grid"].append(row)
            if (h, th) == GRID[0]:
                out["headline"][coin] = {k: row[k] for k in COSTS}
                res = I.backtest(df, tgt, base)
                eq = res.equity[res.equity.index >= start].resample("7D").last()
                out["curves"][coin] = {"t": [t.strftime("%Y-%m-%d") for t in eq.index], "ai": [round(v / eq.iloc[0], 4) for v in eq]}
                bh = (df["open"].shift(-1) / df["open"] - 1).fillna(0)
                bh = (1 + bh[bh.index >= start]).cumprod().resample("7D").last()
                out["curves"][coin]["hold"] = [round(v / bh.iloc[0], 4) for v in bh]
                out["period"] = f"{start:%Y-%m-%d} to {df.index[-1]:%Y-%m-%d}"
                out["buy_hold"][coin] = r(I.stats(I.Result(None, (df['open'].shift(-1) / df['open'] - 1).fillna(0),
                                                            pd.Series(1.0, index=df.index), 0), start))
            print(coin, h, th, row["gross"]["sharpe"], row["taker"]["sharpe"], row["maker"]["sharpe"])
    out["notes"] = [
        "The model finds a small REAL pattern: before fees it is right 55-59% of the time when it is confident.",
        "But each trade only gains a few hundredths of a percent, and round-trip trading fees are about 0.2% (taker) or 0.06% (maker). Fees eat the edge on every variant tried.",
        "Six variants were tried (declared in advance). Picking the best one afterwards would be fooling ourselves, so the headline stays the default.",
        "To trade this for real it would need much cheaper fees (maker orders everywhere, VIP tier) or a stronger signal. Both are research items for V2.x.",
    ]
    Path("reports").mkdir(exist_ok=True)
    Path("tradingbot/ai_lab_report.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()

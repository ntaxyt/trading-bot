"""Check that the real live data sources answer (run by GitHub Actions).

Prints what worked. Exits with an error only if Hyperliquid or every
price source fails. Some exchanges block US servers (GitHub's machines are in
the US), which is expected and fine for users in the EU.
"""
import sys
import time

sys.path.insert(0, ".")
import pandas as pd  # noqa: E402

from tradingbot import live, traders  # noqa: E402

ok_prices, ok_hl = False, False
since = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=1200)
for name in live.SOURCES:
    t = time.time()
    try:
        df = live.recent_candles("BTCUSDT", since, name)
        print(f"prices {name}: OK {len(df)} candles, last {df.index[-1]} close {df['close'].iloc[-1]:,.0f} "
              f"({time.time() - t:.1f}s)")
        ok_prices |= len(df) > 6000
    except Exception as exc:  # noqa: BLE001
        print(f"prices {name}: FAILED {type(exc).__name__}: {str(exc)[:150]}")

try:
    top = traders.top_traders(window="month")
    print(f"hyperliquid leaderboard: OK {len(top)} traders")
    prof = traders.trader_profile(top[0]["address"])
    print(f"hyperliquid profile: OK keys={sorted(prof)[:8]} bot={prof.get('bot', {}).get('label')}")
    ok_hl = True
except Exception as exc:  # noqa: BLE001
    print(f"hyperliquid: FAILED {type(exc).__name__}: {str(exc)[:200]}")

ok_scan = False
try:
    from tradingbot import feeds, scanner
    sc = scanner.Scanner()
    sc.run(score_top=5)
    for f in feeds.snapshot():
        print(f"feed {f['name']}: {f['status']} {f['detail'] or f['error']}")
    top = sc.search(view="buy")["coins"][:5]
    print("scanner:", sc.progress, "| worth a look:", [(c["symbol"], c["verdict"]) for c in top])
    ok_scan = len(sc.coins) > 300
except Exception as exc:  # noqa: BLE001
    print(f"scanner: FAILED {type(exc).__name__}: {str(exc)[:200]}")

sys.exit(0 if ok_prices and ok_hl and ok_scan else 1)

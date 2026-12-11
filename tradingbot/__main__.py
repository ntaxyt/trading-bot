"""Command line:  python -m tradingbot <command>

  research   Download data, test every strategy at every risk level, make the report
  analyze    Read the market right now and say what the bot would do
  paper      Trade with pretend money on live prices (runs until you stop it)
"""
from __future__ import annotations

import argparse
import sys
import webbrowser

from .engine import PROFILES


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tradingbot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("research", help="run all tests and build reports/report.html")
    r.add_argument("--coins", nargs="+", default=["BTC", "ETH", "BNB", "SOL"])
    r.add_argument("--no-open", action="store_true", help="don't open the report in a browser")

    a = sub.add_parser("analyze", help="what does the market look like right now?")
    a.add_argument("coins", nargs="*", default=["BTC", "ETH"])
    a.add_argument("--profile", choices=PROFILES, default="safe")
    a.add_argument("--exchange", default="binance", help="where to read live prices (binance, bybit, okx, kraken...)")
    a.add_argument("--offline", action="store_true", help="use downloaded history only")

    p = sub.add_parser("paper", help="paper trade (pretend money, real prices)")
    p.add_argument("--profile", choices=PROFILES, default="safe")
    p.add_argument("--coins", nargs="+", default=["BTC", "ETH"])
    p.add_argument("--balance", type=float, default=1000.0, help="pretend starting money in USDT")
    p.add_argument("--name", default="default", help="name of this paper account")
    p.add_argument("--exchange", default="binance")
    p.add_argument("--once", action="store_true", help="update once and exit")
    p.add_argument("--offline", action="store_true", help="demo using downloaded history only")

    args = ap.parse_args(argv)
    if args.cmd == "research":
        from pathlib import Path

        from .report import build_report
        from .research import REPORT_DIR, run_all
        symbols = [c.upper() + "USDT" for c in args.coins]
        print("Downloading data (first run takes a few minutes) and testing...")
        table, curves, _ = run_all(symbols)
        import pandas as pd
        eq = pd.concat({f"{s}/{k}": v for s, c in curves.items() for k, v in c.items()}, axis=1)
        main_pair = [s for s in ("BTCUSDT", "ETHUSDT") if s in symbols] or symbols[:1]
        out = build_report(table, eq, REPORT_DIR / "report.html", symbols=main_pair)
        print(f"\nReport saved: {out}")
        if not args.no_open:
            webbrowser.open(Path(out).as_uri())
    elif args.cmd == "analyze":
        import pandas as pd

        from .live import current_market, describe_now, ensemble_signal
        prof = PROFILES[args.profile]
        for c in args.coins:
            sym = c.upper() + "USDT"
            df = current_market(sym, args.exchange, args.offline)
            start = df.index[-1] - pd.Timedelta(days=100)
            sig, parts = ensemble_signal(df, prof, start)
            print(describe_now(sym, df, prof, sig, parts) + "\n")
    elif args.cmd == "paper":
        from .paper import run
        run(args.name, args.profile, args.coins, args.balance, args.exchange, args.once, args.offline)
    return 0


if __name__ == "__main__":
    sys.exit(main())

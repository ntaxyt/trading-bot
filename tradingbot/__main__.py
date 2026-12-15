"""Easiest: double-click "Start Trading Bot" (or run  python -m tradingbot ) to open the dashboard.

Command line (optional):  python -m tradingbot <command>

  start               Open the dashboard and run the bot (the default)

  research            Download data, test every strategy at every risk level, make the report
  research --basket   Also test the memecoin / small-coin basket
  daytest             V3 day-trading research (5m/15m, maker fees, walk-forward, pass gates)
  analyze BTC ETH     Read the market now: what the bot would do and how much it would risk
  basket              What the memecoin / small-coin basket strategy says right now
  paper               Trade with pretend money on live prices (runs until you stop it)
  risk                Risk report for your paper account
  settings            Show your settings and what each one does
  set NAME VALUE      Change a setting, e.g.  set daily_max_loss 3   or   set profit_target 2
  pause / resume      Stop all trading / start again
"""
from __future__ import annotations

import argparse
import sys
import webbrowser

from .engine import PROFILES


def main(argv=None):
    # Windows consoles often can't print symbols like € or ✓; never crash on them.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="python -m tradingbot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("start", help="open the dashboard and run the bot")
    g.add_argument("--offline", action="store_true", help="demo using downloaded history only")
    g.add_argument("--no-browser", action="store_true")

    r = sub.add_parser("research", help="run all tests and build reports/report.html")
    r.add_argument("--coins", nargs="+", default=["BTC", "ETH", "BNB", "SOL"])
    r.add_argument("--basket", action="store_true", help="also test memecoins / small coins")
    r.add_argument("--no-open", action="store_true", help="don't open the report in a browser")

    dt = sub.add_parser("daytest", help="V3 day-trading research: writes reports/daytrade_v3.json + .md")
    dt.add_argument("--coins", nargs="+", default=["BTC", "ETH", "SOL", "BNB"])
    dt.add_argument("--timeframes", nargs="+", default=["5m", "15m"], choices=["5m", "15m"])
    dt.add_argument("--no-baseline", action="store_true", help="skip the 4h swing bot comparison")

    a = sub.add_parser("analyze", help="what does the market look like right now?")
    a.add_argument("coins", nargs="*", help="default: the coins in your settings")
    a.add_argument("--mode", choices=PROFILES, help="default: the mode in your settings")
    a.add_argument("--exchange", default="binance", help="where to read live prices (binance, bybit, okx, kraken...)")
    a.add_argument("--offline", action="store_true", help="use downloaded history only")

    b = sub.add_parser("basket", help="memecoin / small-coin basket signals right now (experimental)")
    b.add_argument("--offline", action="store_true")

    p = sub.add_parser("paper", help="simulated trading (virtual funds, live prices)")
    p.add_argument("--name", default="default", help="name of this simulated account")
    p.add_argument("--exchange", default="binance")
    p.add_argument("--once", action="store_true", help="update once and exit")
    p.add_argument("--offline", action="store_true", help="demo using downloaded history only")
    p.add_argument("--reset", action="store_true", help="start a fresh simulated account with your current settings")

    k = sub.add_parser("risk", help="risk report for your simulated account")
    k.add_argument("--name", default="default")
    k.add_argument("--offline", action="store_true")

    sub.add_parser("settings", help="show your settings explained")
    sub.add_parser("tune", help="auto-tune every risk profile on past prices (takes about an hour)")
    st = sub.add_parser("set", help="change a setting")
    st.add_argument("name")
    st.add_argument("value", nargs="+")
    sub.add_parser("pause", help="close all trades and stop")
    sub.add_parser("resume", help="start trading again")

    args = ap.parse_args(argv)
    if args.cmd is None:
        args = ap.parse_args(["start"])
    from . import settings as S
    if not S.SETTINGS_FILE.exists():
        S.save(S.defaults())
        print(f"Created your settings file: {S.SETTINGS_FILE}\n")

    if args.cmd == "start":
        from .app import serve
        import os
        from .app import PORT
        serve(offline=args.offline, open_browser=not args.no_browser,
              port=int(os.environ.get("TRADINGBOT_PORT") or PORT))  # the supervisor's port (tests use a spare one)
    elif args.cmd == "research":
        from pathlib import Path

        import pandas as pd

        from .report import build_report
        from .research import REPORT_DIR, run_all
        symbols = [c.upper() + "USDT" for c in args.coins]
        print("Downloading data (first run takes a few minutes) and testing...")
        table, curves, _ = run_all(symbols)
        eq = pd.concat({f"{s}/{k}": v for s, c in curves.items() for k, v in c.items()}, axis=1)
        basket = None
        if args.basket:
            from .basket import run_basket
            print("Testing the memecoin / small-coin basket (first run downloads ~34 coins)...")
            bt, bc, _ = run_basket()
            bt.to_csv(REPORT_DIR / "basket_results.csv", index=False)
            bc.to_csv(REPORT_DIR / "basket_curves.csv.gz", compression="gzip")
            basket = (bt, bc)
        main_pair = [s for s in ("BTCUSDT", "ETHUSDT") if s in symbols] or symbols[:1]
        out = build_report(table, eq, REPORT_DIR / "report.html", symbols=main_pair, basket=basket)
        print(f"\nReport saved: {out}")
        if not args.no_open:
            webbrowser.open(Path(out).as_uri())
    elif args.cmd == "daytest":
        from .daytrade.runner import run_all as day_run, write_reports
        print("V3 day-trading research (first run downloads 5-minute candles; takes a while)...")
        out = day_run([c.upper() + "USDT" for c in args.coins], args.timeframes,
                      baseline=not args.no_baseline)
        j, m = write_reports(out)
        print(f"\nSaved: {j}\n       {m}")
        print("Something passed all gates." if out["any_passed"] else "Nothing passed all gates: research lab only.")
    elif args.cmd == "analyze":
        import pandas as pd

        from .live import current_market, describe_now, ensemble_signal
        from .risk import preview_trade
        s = S.load()
        prof = S.profile_from({**s, "mode": args.mode or s["mode"]})
        coins = args.coins or s["coins"]
        money = s["max_money"] / len(coins)
        for c in coins:
            sym = c.upper() + "USDT"
            df = current_market(sym, args.exchange, args.offline)
            start = df.index[-1] - pd.Timedelta(days=100)
            sig, parts = ensemble_signal(df, prof, start)
            print(describe_now(sym, df, prof, sig, parts))
            print("  If it opened a trade now (your money split across coins):")
            print(preview_trade(c.upper(), df, prof, float(sig.iloc[-1]), money, s["max_money"]) + "\n")
    elif args.cmd == "basket":
        from .basket import live_basket_view
        print(live_basket_view(offline=args.offline))
    elif args.cmd == "paper":
        from .paper import run
        run(args.name, args.exchange, args.once, args.offline, args.reset)
    elif args.cmd == "risk":
        from .paper import PaperAccount
        acct = PaperAccount(args.name, offline=args.offline)
        rep = acct.update()
        print(rep[rep.find("TRADE RISK"):])
    elif args.cmd == "tune":
        from .tune import tune
        tune()
    elif args.cmd == "settings":
        print(S.explain())
    elif args.cmd == "set":
        try:
            if S.ALIASES.get(args.name.lower(), args.name.lower()) == "mode":
                print(S.apply_profile("_".join(args.value) if isinstance(args.value, list) else args.value))
            else:
                print(S.set_value(args.name, args.value))
        except ValueError as exc:
            print(f"Not changed: {exc}")
            return 1
    elif args.cmd == "pause":
        print(S.set_value("paused", "true"))
    elif args.cmd == "resume":
        print(S.set_value("paused", "false"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

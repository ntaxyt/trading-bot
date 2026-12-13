"""REAL-MONEY trading on Bybit, with the same rules and safety limits as the
tests. Off unless `live_enabled` is switched on (which needs confirmation).

Safety layers:
* API keys only from the local .env file; never printed or logged.
* Refuses to run if the key can withdraw funds or is read-only.
* Every position gets a stop-loss order placed ON THE EXCHANGE, so it
  protects you even if your computer or internet goes down.
* Checked every minute: daily loss limit, daily profit target (if set) and
  the kill switch. The kill switch also turns real-money trading off.
* Never uses more than `max_money`, split across your coins.
* If futures/leverage aren't available to your account (e.g. some EU
  accounts), it falls back to spot: no leverage, no short selling.

Tip: keep only the bot's money in the account (or use a Bybit sub-account),
because the limits are measured on the account's total balance.
"""
from __future__ import annotations

import csv
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import settings as S
from .engine import daily_vol

LIVE_DIR = Path(__file__).resolve().parent.parent / "live"


def _now():
    return datetime.now(timezone.utc)


class LiveTrader:
    def __init__(self, broker_factory=None, data_fn=None, signal_fn=None, notify=print,
                 state_dir: Path = LIVE_DIR, settings_path: Path = S.SETTINGS_FILE):
        self.broker_factory = broker_factory or self._bybit_factory
        self.data_fn = data_fn or self._market_data
        self.signal_fn = signal_fn or self._team_signal
        self.notify = notify
        self.dir = state_dir
        self.dir.mkdir(exist_ok=True)
        self.state_path = self.dir / "state.json"
        self.settings_path = settings_path
        self.st = json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path.exists() else {
            "day": "", "day_start": 0.0, "peak": 0.0, "halt_day": "", "killed": False,
            "was_enabled": False, "coins": {}, "equity_log": []}
        self.broker = None
        self.market = None
        self.status_msg = "Real-money trading is off."

    # ------------------------------------------------------------ plumbing
    def save(self):
        self.state_path.write_text(json.dumps(self.st, indent=1), encoding="utf-8")

    def settings(self):
        return S.load(self.settings_path)

    def log_order(self, coin, qty, price, reason):
        f = self.dir / "orders.csv"
        new = not f.exists()
        with open(f, "a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["time_utc", "coin", "qty", "price", "reason"])
            w.writerow([_now().isoformat(timespec="seconds"), coin, f"{qty:.8g}", f"{price:.8g}", reason])

    @staticmethod
    def _bybit_factory(s, market):
        from .broker import BybitBroker
        from .secrets import api_keys
        key, secret = api_keys(practice=s["live_testnet"])
        if not key or not secret:
            which = "practice (fake-money)" if s["live_testnet"] else "real-money"
            raise RuntimeError(f"No {which} API key found. Add it in the dashboard (Settings > Exchange & keys).")
        return BybitBroker(key, secret, testnet=s["live_testnet"], eu=s["live_exchange"] == "bybit_eu",
                           market=market, practice=s.get("live_practice", "demo"))

    @staticmethod
    def _market_data(coin, s):
        from .live import current_market
        return current_market(coin.upper() + "USDT", "bybit")

    @staticmethod
    def _team_signal(df, prof):
        from .live import ensemble_signal
        sig, _ = ensemble_signal(df, prof, df.index[-1] - pd.Timedelta(days=100))
        return float(sig.iloc[-1])

    def profile(self, s):
        prof = S.profile_from(s)
        if self.market == "spot":
            prof = replace(prof, market="spot", allow_short=False, max_leverage=1.0,
                           fee=max(prof.fee, 0.001))
        return prof

    # ------------------------------------------------------------ connect
    def connect(self, s) -> bool:
        """Connect and check the key. Returns False (and switches live off) on problems."""
        want = S.profile_from(s).market
        try:
            b = self.broker_factory(s, want)
            kc = b.check(s["coins"])
            if want == "futures" and not kc.futures_ok:
                self.notify("Futures/leverage are not available on this account: using SPOT "
                            "(no leverage, no short selling) instead.")
                b = self.broker_factory(s, "spot")
                kc = b.check(s["coins"])
        except Exception as exc:
            self._disable(f"Could not connect to the exchange: {exc}")
            return False
        if not kc.ok:
            self._disable("Real-money trading refused: " + " ".join(kc.problems))
            return False
        for w in kc.warnings:
            self.notify("Warning: " + w)
        self.broker, self.market = b, b.market
        where = (("DEMO" if s.get("live_practice", "demo") == "demo" else "TESTNET") + " (practice money)") if s["live_testnet"] else "REAL MONEY"
        self.status_msg = f"Connected to {s['live_exchange']} {self.market}, {where}."
        self.notify(self.status_msg)
        return True

    def _disable(self, reason):
        S.set_value("live_enabled", "false", self.settings_path)
        self.st["was_enabled"] = False
        self.status_msg = reason
        self.notify(reason)
        self.save()

    # ------------------------------------------------------------ actions
    def _restore_stop(self, coin):
        """After a failed order, put the stop loss back on whatever is still open."""
        stop = self.st["coins"].get(coin, {}).get("stop")
        if not stop:
            return
        try:
            q = self.broker.position(coin)
            if q:
                self.broker.cancel_all(coin)
                self.broker.place_stop(coin, q, stop)
        except Exception as exc:
            self.notify(f"{coin}: stop loss could NOT be restored ({exc}). CHECK THE EXCHANGE APP.")

    def close_all(self, s, reason) -> bool:
        """Close everything. Returns False if any trade could not be closed."""
        closed = True
        for coin in sorted(set(s["coins"]) | set(self.st["coins"])):
            try:
                self.broker.cancel_all(coin)
                q = self.broker.position(coin)
                if q:
                    px = self.broker.price(coin)
                    self.broker.order(coin, -q, reduce_only=True)
                    self.log_order(coin, -q, px, reason)
            except Exception as exc:
                closed = False
                self.notify(f"{coin}: could not close ({exc}). CHECK THE EXCHANGE APP.")
                self._restore_stop(coin)
                continue
            c = self.st["coins"].setdefault(coin, {})
            c.update(dir=0, stop=0.0)
        self.save()
        return closed

    def monitor(self):
        """Run about every minute: on/off switch and the account-level limits."""
        s = self.settings()
        enabled = s["live_enabled"]
        if not enabled:
            if self.st["was_enabled"]:
                if s["live_close_on_off"] and self.broker:
                    self.close_all(s, "switched off")
                    self.notify("Real-money trading OFF. All trades closed.")
                else:
                    self.notify("Real-money trading OFF. No new trades; open trades keep their stop losses.")
                self.st["was_enabled"] = False
                self.status_msg = "Real-money trading is off."
                self.save()
            return
        if not self.st["was_enabled"] or self.broker is None:
            if not self.connect(s):
                return
            first = not self.st["was_enabled"]
            self.st["was_enabled"] = True
            if first:
                self.st["killed"] = False
                self.st["peak"] = 0.0  # fresh kill-switch reference
        prof = self.profile(s)
        try:
            eq = self.broker.equity(s["coins"])
        except Exception as exc:
            self.notify(f"Could not read balance ({exc}); will retry.")
            return
        today = _now().strftime("%Y-%m-%d")
        if self.st["day"] != today:
            self.st.update(day=today, day_start=eq)
        self.st["peak"] = max(self.st["peak"], eq)
        self.st["equity_log"] = (self.st["equity_log"] + [[_now().isoformat(timespec="minutes"), round(eq, 2)]])[-5000:]
        ds = self.st["day_start"] or eq
        # "killed" while still enabled means an earlier kill-switch close failed: retry.
        if self.st["killed"] or eq < self.st["peak"] * (1 - prof.kill_switch_dd):
            self.st["killed"] = True
            if not self.close_all(s, "kill switch"):
                self.save()
                return  # stay on and try again in a minute
            self.st["kill_count"] = self.st.get("kill_count", 0) + 1
            self._disable(f"KILL SWITCH: balance {eq:,.2f} is {prof.kill_switch_dd:.0%} below its best. "
                          "All trades closed and real-money trading switched OFF. Review before turning it on again.")
            return
        if self.st["halt_day"] != today:
            if eq < ds * (1 - prof.daily_loss_limit):
                if self.close_all(s, "daily loss limit"):  # otherwise retry next minute
                    self.st["halt_day"] = today
                    self.st.setdefault("limit_days", []).append(today)
                    self.notify(f"Daily loss limit hit ({eq / ds - 1:+.2%}). All trades closed until tomorrow (UTC).")
            elif prof.daily_profit_target > 0 and eq >= ds * (1 + prof.daily_profit_target):
                if self.close_all(s, "profit target"):
                    self.st["halt_day"] = today
                    self.notify(f"Daily profit target reached ({eq / ds - 1:+.2%}). Gains locked in until tomorrow (UTC).")
        if s["paused"] and any(c.get("dir") for c in self.st["coins"].values()):
            if self.close_all(s, "paused"):
                self.notify("Paused: all trades closed.")
        self.save()

    def on_candle(self):
        """Run when a new 4-hour candle closes: follow the team signal."""
        s = self.settings()
        if not (s["live_enabled"] and self.broker) or s["paused"] or self.st["killed"]:
            return
        if self.st["halt_day"] == _now().strftime("%Y-%m-%d"):
            return
        prof = self.profile(s)
        eq = self.broker.equity(s["coins"])
        alloc = min(float(s["max_money"]), eq) / len(s["coins"])
        for coin in s["coins"]:
            try:
                self._trade_coin(coin, s, prof, alloc)
            except Exception as exc:
                self.notify(f"{coin}: trade failed ({exc}). Will try again next candle.")
                self._restore_stop(coin)  # the old stop was cancelled before the order
        self.save()

    def _trade_coin(self, coin, s, prof, alloc):
        b = self.broker
        c = self.st["coins"].setdefault(coin, {"dir": 0, "stop": 0.0, "entry": 0.0, "stopped_dir": 0})
        pos = b.position(coin)
        price = b.price(coin)
        if c.get("dir") and pos == 0:  # the exchange closed us: stop loss hit
            c["stopped_dir"] = c["dir"]
            c["dir"] = 0
            self.notify(f"{coin}: stop loss was hit on the exchange.")
        df = self.data_fn(coin, s)
        sig = self.signal_fn(df, prof)
        d = int(np.sign(sig))
        if d < 0 and not prof.allow_short:
            d = 0
        if d != c.get("stopped_dir", 0):
            c["stopped_dir"] = 0
        if d != 0 and d == c.get("stopped_dir", 0):
            d = 0  # wait for a fresh signal after a stop-out
        sd = prof.stop_vol_mult * float(daily_vol(df).iloc[-1])
        if not (sd > 0):
            return
        frac = min(prof.risk_per_trade / sd, prof.max_leverage) * min(abs(sig), 1.0) if d else 0.0
        target = d * frac * alloc / price
        cur_frac = abs(pos) * price / alloc if alloc > 0 else 0
        flip = pos * target < 0
        change = flip or (target == 0 and pos != 0) or (pos == 0 and target != 0) or \
            abs(frac - cur_frac) > prof.rebalance_band * max(frac, cur_frac)
        if not change:
            return
        assert abs(target) * price <= alloc * prof.max_leverage * 1.01, "position size safety check"
        b.cancel_all(coin)
        if pos != 0 and (flip or target == 0):
            b.order(coin, -pos, reduce_only=True)
            self.log_order(coin, -pos, price, "exit" if target == 0 else "flip")
            pos = 0.0
        dq = b.round_qty(coin, target - pos) if target != pos else 0.0
        if dq and abs(dq) >= b.min_qty(coin):
            b.order(coin, dq, reduce_only=(abs(target) < abs(pos)), price=price)
            self.log_order(coin, dq, price, "enter" if pos == 0 else "resize")
            if not s["live_testnet"]:
                self.st["real_trades"] = self.st.get("real_trades", 0) + 1
        new = b.position(coin)
        if new:
            if int(np.sign(new)) != c.get("dir"):
                c["entry"] = price
                c["stop"] = price * (1 - sd) if new > 0 else price * (1 + sd)
            b.place_stop(coin, new, c["stop"])
            c["dir"] = int(np.sign(new))
            side = "LONG" if new > 0 else "SHORT"
            risk_money = abs(new) * abs(price - c["stop"])
            self.notify(f"{coin}: {side} {abs(new):.6g} (~{abs(new) * price:,.2f} USDT), stop {c['stop']:,.6g}, "
                        f"risk if stopped ~{risk_money:,.2f} USDT")
        else:
            c.update(dir=0, stop=0.0)
            self.notify(f"{coin}: no position now.")

    def status(self) -> dict:
        s = self.settings()
        out = {"enabled": s["live_enabled"], "testnet": s["live_testnet"], "exchange": s["live_exchange"],
               "market": self.market, "message": self.status_msg, "killed": self.st["killed"],
               "halted_today": self.st["halt_day"] == _now().strftime("%Y-%m-%d"),
               "equity_log": self.st["equity_log"][-500:], "positions": []}
        if self.broker and s["live_enabled"]:
            for coin in sorted(set(s["coins"]) | set(self.st["coins"])):
                try:
                    q = self.broker.position(coin)
                    if q:
                        c = self.st["coins"].get(coin, {})
                        out["positions"].append({"coin": coin, "qty": q, "price": self.broker.price(coin),
                                                 "entry": c.get("entry"), "stop": c.get("stop")})
                except Exception:
                    pass
        return out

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
* After the app starts (including after a crash) it HOLDS: no new real trades until the app's
  health check passes, and first it re-confirms every open position's stop loss on the exchange.
* If the exchange or the internet can't be reached, it waits and tries again (30 s, 1 min, 2 min
  ... up to 10 min) instead of switching off. Open trades keep their exchange-side stop losses.
* If futures/leverage aren't available to your account (e.g. some EU
  accounts), it falls back to spot: no leverage, no short selling.

Tip: keep only the bot's money in the account (or use a Bybit sub-account),
because the limits are measured on the account's total balance.
"""
from __future__ import annotations

import csv
import json
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import safeio
from . import settings as S
from .engine import daily_vol

LIVE_DIR = Path(__file__).resolve().parent.parent / "live"


def _now():
    return datetime.now(timezone.utc)


NET_WORDS = ("network", "timed out", "timeout", "connection", "unreachable", "temporarily", "name resolution",
             "nodename", "getaddrinfo", "ssl", "503", "502", "504", "ddos", "exchangenotavailable", "max retries")


def is_network_error(exc: Exception) -> bool:
    """A lost internet/exchange connection (try again later), as opposed to a key problem."""
    names = " ".join(c.__name__ for c in type(exc).__mro__).lower()
    if any(k in names for k in ("authentication", "permissiondenied", "accountsuspended", "invalidnonce")):
        return False
    return any(k in names for k in ("networkerror", "timeout", "connectionerror", "exchangenotavailable",
                                    "ddosprotection", "urlerror")) or any(k in str(exc).lower() for k in NET_WORDS)


class LiveTrader:
    def __init__(self, broker_factory=None, data_fn=None, signal_fn=None, notify=print,
                 state_dir: Path = LIVE_DIR, settings_path: Path = S.SETTINGS_FILE, hold: bool = False):
        self.broker_factory = broker_factory or self._bybit_factory
        self.data_fn = data_fn or self._market_data
        self.signal_fn = signal_fn or self._team_signal
        self.notify = notify
        self.dir = state_dir
        self.dir.mkdir(exist_ok=True)
        self.state_path = self.dir / "state.json"
        self.settings_path = settings_path
        self.st = safeio.read_json(self.state_path, None) or {
            "day": "", "day_start": 0.0, "peak": 0.0, "halt_day": "", "killed": False,
            "was_enabled": False, "coins": {}, "equity_log": []}
        self.broker = None
        self.market = None
        self.status_msg = "Real-money trading is off."
        # Safety hold: no NEW real trades until the app's health check passes (set on every app start).
        self.hold = hold
        self.stops_checked = not hold
        self.net_fails, self.retry_at = 0, 0.0

    # ------------------------------------------------------------ plumbing
    def save(self):
        safeio.write_json(self.state_path, self.st)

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
        from . import datacheck
        from .live import BAR, current_market
        df = current_market(coin.upper() + "USDT", "bybit")
        datacheck.check_fresh(df, BAR, coin)  # never trade real money on old prices
        return df

    @staticmethod
    def _team_signal(df, prof):
        from .live import ensemble_signal
        sig, _ = ensemble_signal(df, prof, df.index[-1] - pd.Timedelta(days=100))
        v = float(sig.iloc[-1])
        return v if abs(v) >= S.signal_filter(S.load()) else 0.0  # auto-tuner's weak-signal filter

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
            if is_network_error(exc):
                self._net_down(exc)
                return False
            self._disable(f"Could not connect to the exchange: {exc}")
            return False
        if not kc.ok:
            self._disable("Real-money trading refused: " + " ".join(kc.problems))
            return False
        for w in kc.warnings:
            self.notify("Warning: " + w)
        self.broker, self.market = b, b.market
        self._net_up()
        where = (("DEMO" if s.get("live_practice", "demo") == "demo" else "TESTNET") + " (practice money)") if s["live_testnet"] else "REAL MONEY"
        self.status_msg = f"Connected to {s['live_exchange']} {self.market}, {where}."
        self.notify(self.status_msg)
        return True

    def _net_down(self, exc):
        """Lost the exchange or the internet: wait and try again (30 s, 1, 2, 4, 8, then every 10 min)."""
        self.net_fails += 1
        wait = min(600, 30 * 2 ** (self.net_fails - 1))
        self.retry_at = time.time() + wait
        self.broker = None
        self.status_msg = f"Can't reach the exchange right now. Trying again in {wait // 60 or wait} {'min' if wait >= 60 else 's'}."
        if self.net_fails == 1 or self.net_fails % 6 == 0:
            self.notify(f"✕ Can't reach the exchange ({str(exc)[:120]}). Real-money trading waits and tries again "
                        "by itself. Open trades keep their stop losses on the exchange.")

    def _net_up(self):
        if self.net_fails:
            self.notify("✓ Exchange connection is back. Real-money trading carries on.")
        self.net_fails, self.retry_at = 0, 0.0

    def protect_open_positions(self, s) -> bool:
        """After a restart: make sure every open position still has its stop loss on the exchange.
        Places the recorded stop again (a duplicate reduce-only stop is harmless); a position with no
        usable stop gets a safety stop 5% away; one already past its stop is closed, as the stop would have."""
        b = self.broker
        for coin in sorted(set(s["coins"]) | set(self.st["coins"])):
            try:
                q = b.position(coin)
                c = self.st["coins"].setdefault(coin, {"dir": 0, "stop": 0.0, "entry": 0.0, "stopped_dir": 0})
                if not q:
                    if c.get("dir"):
                        c.update(dir=0, stop=0.0)
                    continue
                px = b.price(coin)
                stop = float(c.get("stop") or 0)
                if stop > 0 and ((q > 0 and stop >= px) or (q < 0 and stop <= px)):
                    b.order(coin, -q, reduce_only=True)
                    self.log_order(coin, -q, px, "stop (after restart)")
                    c.update(dir=0, stop=0.0)
                    self.notify(f"✓ {coin}: price had passed its stop loss while the bot was down, so the trade "
                                "was closed, as the stop would have done.")
                    continue
                if stop <= 0:
                    stop = px * (0.95 if q > 0 else 1.05)
                    self.notify(f"✓ {coin}: an open trade had no stop loss on record, so a safety stop was set 5% away.")
                b.place_stop(coin, q, stop)
                c.update(dir=int(np.sign(q)), stop=stop)
                self.notify(f"✓ {coin}: stop loss confirmed on the exchange at {stop:,.6g}.")
            except Exception as exc:  # noqa: BLE001
                self.notify(f"✕ {coin}: couldn't confirm its stop loss yet ({str(exc)[:120]}). No new real trades "
                            "until it is confirmed. Trying again in a minute.")
                return False
        self.stops_checked = True
        self.save()
        return True

    def release_hold(self):
        """Called by the app when its health check passes."""
        if self.hold:
            self.hold = False
            if self.settings()["live_enabled"]:
                self.notify("✓ Health check passed after start-up: real-money trading may open new trades again.")

    def _disable(self, reason):
        S.set_value("live_enabled", "false", self.settings_path)
        self.st["was_enabled"] = False
        self.status_msg = reason
        self.notify(reason)
        self.save()

    # ------------------------------------------------------------ actions
    def close_all(self, s, reason):
        for coin in sorted(set(s["coins"]) | set(self.st["coins"])):
            try:
                self.broker.cancel_all(coin)
                q = self.broker.position(coin)
                if q:
                    px = self.broker.price(coin)
                    self.broker.order(coin, -q, reduce_only=True)
                    self.log_order(coin, -q, px, reason)
            except Exception as exc:
                self.notify(f"{coin}: could not close ({exc}). CHECK THE EXCHANGE APP.")
            c = self.st["coins"].setdefault(coin, {})
            c.update(dir=0, stop=0.0)
        self.save()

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
            if time.time() < self.retry_at:
                return  # waiting after a lost connection
            if not self.connect(s):
                return
            first = not self.st["was_enabled"]
            self.st["was_enabled"] = True
            if first:
                self.st["killed"] = False
                self.st["peak"] = 0.0  # fresh kill-switch reference
        if self.hold and not self.stops_checked:
            self.protect_open_positions(s)
        prof = self.profile(s)
        try:
            eq = self.broker.equity(s["coins"])
        except Exception as exc:
            if is_network_error(exc):
                self._net_down(exc)
                return
            self.notify(f"Could not read balance ({exc}); will retry.")
            return
        self._net_up()
        today = _now().strftime("%Y-%m-%d")
        if self.st["day"] != today:
            self.st.update(day=today, day_start=eq)
        week = _now().strftime("%G-W%V")
        if self.st.get("week") != week:
            self.st.update(week=week, week_start=eq)
        self.st["peak"] = max(self.st["peak"], eq)
        self.st["equity_log"] = (self.st["equity_log"] + [[_now().isoformat(timespec="minutes"), round(eq, 2)]])[-5000:]
        ds = self.st["day_start"] or eq
        if eq < self.st["peak"] * (1 - prof.kill_switch_dd):
            self.close_all(s, "kill switch")
            self.st["killed"] = True
            self.st["kill_count"] = self.st.get("kill_count", 0) + 1
            self._disable(f"KILL SWITCH: balance {eq:,.2f} is {prof.kill_switch_dd:.0%} below its best. "
                          "All trades closed and real-money trading switched OFF. Review before turning it on again.")
            return
        if self.st["halt_day"] != today:
            if eq < ds * (1 - prof.daily_loss_limit):
                self.close_all(s, "daily loss limit")
                self.st["halt_day"] = today
                self.st.setdefault("limit_days", []).append(today)
                self.notify(f"Daily loss limit hit ({eq / ds - 1:+.2%}). All trades closed until tomorrow (UTC).")
            elif prof.daily_profit_target > 0 and eq >= ds * (1 + prof.daily_profit_target):
                self.close_all(s, "profit target")
                self.st["halt_day"] = today
                self.notify(f"Daily profit target reached ({eq / ds - 1:+.2%}). Gains locked in until tomorrow (UTC).")
        if s["paused"] and any(c.get("dir") for c in self.st["coins"].values()):
            self.close_all(s, "paused")
            self.notify("Paused: all trades closed.")
        self.save()

    def on_candle(self):
        """Run when a new 4-hour candle closes: follow the team signal."""
        s = self.settings()
        if not (s["live_enabled"] and self.broker) or s["paused"] or self.st["killed"] or self.hold:
            return
        if self.st["halt_day"] == _now().strftime("%Y-%m-%d"):
            return
        prof = self.profile(s)
        eq = self.broker.equity(s["coins"])
        alloc = min(float(s["max_money"]), eq) / len(s["coins"])
        plans = {}
        for coin in s["coins"]:
            try:
                df = self.data_fn(coin, s)
                plans[coin] = (df, self.signal_fn(df, prof))
            except Exception as exc:
                self.notify(f"{coin}: trade failed ({exc}). Will try again next candle.")
        verdicts = self.guard(plans, prof, s, eq)
        for coin, (df, sig) in plans.items():
            try:
                self._trade_coin(coin, s, prof, alloc, df=df, sig=sig, scale=verdicts.get(coin, (1.0, None))[0])
            except Exception as exc:
                self.notify(f"{coin}: trade failed ({exc}). Will try again next candle.")
        self.save()

    def guard(self, plans: dict, prof, s, eq) -> dict:
        """The risk guard, across all coins at once, before any order: coin -> (size multiplier, verdict).
        It can only SHRINK or BLOCK a trade (multiplier 0..1), never make one bigger than before. If the
        guard itself fails, trading carries on exactly as it did without it, and you get a message."""
        from . import riskguard as G, riskport as P
        frames = {c: df for c, (df, sig) in plans.items() if sig == sig}
        if not frames:
            return {}
        try:
            lim = G.limits_for(prof.name)
            sigs = {c: pd.Series(0.0, index=df.index) for c, df in frames.items()}
            for c in frames:
                sigs[c].iloc[-1] = float(plans[c][1])
            book = G.Book(float(eq), float(max(self.st.get("peak", 0.0), eq)),
                          float(self.st.get("week_start") or eq), kill_switch_dd=prof.kill_switch_dd)
            held = {}
            for c in frames:  # open trades, scored on what their stop would cost from today's price
                q = self.broker.position(c)
                stop = float(self.st["coins"].get(c, {}).get("stop") or 0)
                if q and eq > 0:
                    px = self.broker.price(c)
                    risk = abs(q) * (abs(px - stop) if stop > 0 else px)
                    held[c] = (risk / eq, abs(q) * px / (eq / len(s["coins"])))
            weight = (min(float(s["max_money"]), eq) / len(s["coins"])) / eq if eq > 0 else None
            v = P.verdicts_now(frames, sigs, prof, lim, len(s["coins"]), book, open_risk=held, weight=weight)
        except Exception as exc:  # noqa: BLE001
            self.notify(f"Risk guard skipped this candle ({str(exc)[:120]}); trades use the normal sizes.")
            return {}
        out = {c: (min(1.0, max(0.0, x.scale)), x) for c, x in v["coins"].items()}
        last = self.st.setdefault("guard_last", {})
        rows = []
        for c, (m, x) in out.items():
            if x.action != G.ALLOW:
                rows.append([_now().isoformat(timespec="seconds"), c, x.action, f"{m:.3f}", x.score,
                             next((t for ok, t in x.reasons if not ok), "")])
                if last.get(c) != x.action:
                    self.notify(f"{c}: risk guard {x.summary()}")
            last[c] = x.action
        if rows:
            f = self.dir / "guard.csv"
            new = not f.exists()
            with open(f, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["time_utc", "coin", "action", "size", "score", "reason"])
                w.writerows(rows)
        self.st["guard_now"] = {"time": _now().isoformat(timespec="minutes"), "book": v["book"].to_dict(),
                                "coins": {c: x.to_dict() for c, x in v["coins"].items()}}
        return out

    def _trade_coin(self, coin, s, prof, alloc, df=None, sig=None, scale=1.0):
        b = self.broker
        scale = min(1.0, max(0.0, float(scale)))  # the guard may only shrink a trade
        c = self.st["coins"].setdefault(coin, {"dir": 0, "stop": 0.0, "entry": 0.0, "stopped_dir": 0})
        pos = b.position(coin)
        price = b.price(coin)
        if c.get("dir") and pos == 0:  # the exchange closed us: stop loss hit
            c["stopped_dir"] = c["dir"]
            c["dir"] = 0
            self.notify(f"{coin}: stop loss was hit on the exchange.")
        df = self.data_fn(coin, s) if df is None else df
        last = float(df["close"].iloc[-1])
        if not (price > 0) or abs(price / last - 1) > 0.15:
            raise RuntimeError(f"exchange price {price:,.6g} and the latest candle {last:,.6g} are far apart; "
                               "skipping this coin until they agree")
        sig = self.signal_fn(df, prof) if sig is None else sig
        if sig != sig:  # NaN: never trade on an undefined signal
            raise RuntimeError("the strategy gave no answer (not enough data); staying out")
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
        frac = min(prof.risk_per_trade / sd, prof.max_leverage) * min(abs(sig), 1.0) * scale if d else 0.0
        if d and frac == 0.0:
            d = 0  # blocked by the risk guard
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
               "equity_log": self.st["equity_log"][-500:], "positions": [], "guard": self.st.get("guard_now")}
        if self.broker and s["live_enabled"]:
            for coin in sorted(set(s["coins"]) | set(self.st["coins"])):
                try:
                    q = self.broker.position(coin)
                    if q:
                        c = self.st["coins"].get(coin, {})
                        out["positions"].append({"coin": coin, "qty": q, "price": self.broker.price(coin),
                                                 "entry": c.get("entry"), "stop": c.get("stop"),
                                                 "guard": ((self.st.get("guard_now") or {}).get("coins") or {}).get(coin)})
                except Exception:
                    pass
        return out

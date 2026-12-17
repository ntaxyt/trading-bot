"""The whole bot in one process: paper trading, real-money trading (when
switched on), copy trading, Telegram, achievements, and the dashboard at
http://127.0.0.1:8765 (only reachable from your own computer)."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import urllib.request
import secrets as pysecrets
import threading
import time
import traceback
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd

from . import safeio
from . import selfheal as SH
from . import __label__, __version__
from . import achievements as A
from . import copytrade, feeds
from . import journal as J
from . import remote as R
from . import updater as U
from . import manual as M
from . import settings as S
from .engine import profile_info
from .tune import load_tuned
from .indicators import bot_activity, market_regime

ROOT = Path(__file__).resolve().parent.parent
UI_FILE = ROOT / "ui.json"
PRESETS_FILE = ROOT / "presets.json"
DASHBOARD_HTML = Path(__file__).resolve().parent / "dashboard.html"
PORT = 8765
UI_DEFAULTS = {"theme": "dark", "accent": "#d4d4d8", "good": "#0aac23", "bad": "#dc3c3d",
               "amber": "#f2a600", "order": [], "hidden": [], "favorites": ["BTC", "ETH", "SOL"],
               "lists": {}, "tips": True, "glass": True, "glass_tint": 25, "glass_clear": 55, "show_sources": False, "net_meter": True}
CONFIRM_WORD = "YES"


OLD_DEFAULT_ACCENT = "#257de0"


def load_ui() -> dict:
    """Saved look, with the new graphite accent unless you picked a colour yourself."""
    saved = _read_json(UI_FILE, {})
    if saved.get("accent") in (OLD_DEFAULT_ACCENT, "#a1a1aa") and not saved.get("accent_picked"):
        saved.pop("accent")
    return {**UI_DEFAULTS, **saved}


STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC = {"/icon-180.png": (STATIC_DIR / "icon-180.png", "image/png"),
          "/icon-512.png": (STATIC_DIR / "icon-512.png", "image/png"),
          "/sw.js": (STATIC_DIR / "sw.js", "text/javascript")}
MANIFEST = {"name": "Trading Bot", "short_name": "Bot", "display": "standalone", "start_url": "/", "scope": "/",
            "background_color": "#000000", "theme_color": "#000000",
            "icons": [{"src": "/icon-180.png", "sizes": "180x180", "type": "image/png"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}


def _read_json(p, default):
    return safeio.read_json(p, default)


class App:
    def __init__(self, offline=False):
        from .live_trader import LiveTrader
        from .paper import PaperAccount
        if not S.SETTINGS_FILE.exists():
            S.save(S.defaults())
        self.offline = offline
        self.notes = deque(maxlen=60)
        from .scanner import Scanner
        self.scanner = Scanner()
        self.scan_every = 30 * 60
        self.doing = "Starting up..."
        try:
            J.backfill_from_log(ROOT / "paper" / "default_log.csv", self.paper.st["fixed"]["max_money"])
        except Exception as exc:  # noqa: BLE001
            print(f"(journal backfill: {exc})")
        self.paper = PaperAccount("default", offline=offline)
        self.live = LiveTrader(notify=self.notify, hold=True)  # no new real trades until the health check passes
        self.hb = SH.Heartbeat()
        self.phone_state: dict = {}
        self.gate = {"ok": False, "text": "Starting up..."}
        self.copier = copytrade.Copier(self.live)
        from .aitrader import AIPaper
        self.ai = AIPaper(offline=offline)
        from .assistant import Assistant
        self.assistant = Assistant(ROOT / "assistant_chat.json")
        self.market, self.achievements = {}, {}
        self.research_state = "idle"
        self.lock = threading.Lock()
        self.last_bar = None
        self.fails, self.retry_at = 0, 0.0
        self.data = {"state": "loading", "text": "Getting the latest prices..."}

    # ------------------------------------------------------------ messages
    def notify(self, msg):
        now = pd.Timestamp.now(tz="UTC")
        t = now.strftime("%H:%M")
        if self.notes and self.notes[0]["text"] == msg:  # same message again: don't spam
            self.notes[0].update(time=t, count=self.notes[0].get("count", 1) + 1)
            return
        self.notes.appendleft({"time": t, "ts": now.isoformat(), "text": msg})
        try:
            J.add_event(msg, kind="achievement" if msg.startswith("Achievement") else "note")
        except Exception:
            pass
        print(f"[{t} UTC] {msg}")
        try:
            self.paper.tg.send(msg)
        except Exception:
            pass

    # ------------------------------------------------------------ main loop
    def tick(self, force=False):
        with self.lock:
            changed = self.paper.sync_settings()
            changed |= self.handle_telegram()
            try:
                self.live.monitor()
                self.copier.step()
            except Exception as exc:
                self.notify(f"Live check failed: {exc}")
            bar = pd.Timestamp.now(tz="UTC").floor("4h")
            due = bar != self.last_bar and time.time() >= self.retry_at
            if due or changed or force:
                self.doing = "Getting the latest prices for " + ", ".join(S.load()["coins"]) + "..."
                try:
                    self.paper.update()
                    self.live.on_candle()
                    self.refresh_market()
                    self.last_bar = bar
                    if self.fails:
                        self.notify("Prices are loading again. All good.")
                    self.fails, self.retry_at = 0, 0.0
                    self.data = {"state": "ok", "text": "Live prices",
                                 "updated": pd.Timestamp.now(tz="UTC").isoformat()}
                    self.write_journal()
                except Exception as exc:
                    self.fails += 1
                    wait = min(600, 30 * 2 ** (self.fails - 1))  # 30s, 1m, 2m, 4m ... 10m
                    self.retry_at = time.time() + wait
                    self.data = {"state": "error", "text": str(exc)[:300], "retry_in": wait}
                    self.notify(f"Couldn't update prices: {str(exc)[:200]}")
                    traceback.print_exc()
            self.check_safety_gate()
            self.refresh_achievements()
        self.announce()
        self.manual_tick()
        try:
            s = S.load()
            if s["ai_paper"] and not self.offline:
                self.ai.step_async(s["coins"])
        except Exception as exc:  # noqa: BLE001
            print(f"(AI paper trader: {exc})")

    def safety_gate(self) -> tuple[bool, str]:
        """Must pass before real-money trading may open NEW trades after the app starts."""
        s = S.load()
        if not s["live_enabled"]:
            return False, "Real-money trading is off."
        if self.live.broker is None:
            return False, "Waiting for the exchange connection."
        if not self.live.stops_checked:
            return False, "Confirming open trades' stop losses on the exchange."
        if (self.data or {}).get("state") != "ok":
            return False, "Waiting for live prices."
        free = SH.disk_free(ROOT)
        if 0 <= free < 200 * 1024 ** 2:
            return False, "The disk is almost full: no new real trades until there's space."
        return True, "All checks passed."

    def check_safety_gate(self):
        ok, why = self.safety_gate()
        self.gate = {"ok": ok, "text": why}
        if ok and self.live.hold:
            self.live.release_hold()
            try:
                self.live.on_candle()  # the trade the hold may have skipped
            except Exception as exc:  # noqa: BLE001
                self.notify(f"Live trade after the safety check failed: {exc}")

    @staticmethod
    def drain_repairs():
        for note in safeio.repairs(clear=True):  # damaged files fixed by safeio / settings
            SH.log(note, ok="no backup" not in note)

    def announce(self):
        """Show repairs (also ones done while the app was down) as a toast, in Activity and on Telegram."""
        self.drain_repairs()
        try:
            for ev in SH.unannounced(ROOT):
                self.notify(("✓ " if ev.get("ok") else "✕ ") + ev["text"])
        except Exception:  # noqa: BLE001
            pass

    def maintenance(self, port=PORT):
        """Every few minutes: logs, disk space and the phone link."""
        time.sleep(60)
        while True:
            for step in (SH.rotate_logs, SH.free_space):
                try:
                    step(ROOT)
                except Exception as exc:  # noqa: BLE001
                    print(f"(self-repair {step.__name__}: {exc})")
            try:
                SH.phone_link_check(self.phone_state, R.enabled, R.tailscale_state,
                                    lambda: R.serving(port), lambda: R.start_serve(port))
            except Exception as exc:  # noqa: BLE001
                print(f"(phone link check: {exc})")
            time.sleep(300)

    def manual_tick(self):
        """Your own paper trades: stop losses and the value history (every 5 minutes)."""
        if self.offline or time.time() - getattr(self, "_manual_at", 0) < 300:
            return
        self._manual_at = time.time()
        try:
            for msg in M.check_paper_stops():
                self.notify(msg)
            if M.load_paper()["holdings"] or M.load_paper()["trades"]:
                M.log_paper_value()
        except Exception as exc:  # noqa: BLE001
            print(f"(your simulated wallet: {exc})")

    def eur_rate(self) -> float | None:
        """How many euros one USDT is worth (CoinGecko, cached 15 minutes)."""
        if time.time() - getattr(self, "_eur_at", 0) < 900:
            return self._eur
        self._eur_at = time.time()
        try:
            from .net import fetch_json
            self._eur = float(fetch_json("https://api.coingecko.com/api/v3/simple/price?ids=tether&vs_currencies=eur",
                                         timeout=10)["tether"]["eur"])
        except Exception:  # noqa: BLE001
            self._eur = getattr(self, "_eur", None)
        return self._eur

    def sleeves(self, mode: str) -> dict:
        """Bot / You / Copy, side by side."""
        from . import trades as TR
        names = {a[:8]: (c.get("name") or a[:8]) for a, c in copytrade.load().items()}
        if mode == "real":
            try:
                pos = self.live.status().get("positions", [])
            except Exception:  # noqa: BLE001
                pos = []
            book = TR.from_orders(self.live.dir / "orders.csv", getattr(self.paper, "_frames", {}), pos, names)
        else:
            book = list(getattr(self.paper, "trade_book", []))
            try:
                book += M.paper_trades()
            except Exception:  # noqa: BLE001
                book += M.paper_trades(price_fn=lambda c: (_ for _ in ()).throw(ValueError()))
        TR.attach_charts(book, getattr(self.paper, "_frames", {}) or {})
        out = {}
        for t in book:
            out.setdefault(t.get("sleeve", "bot"), []).append(t)
        res = {}
        for k, ts in out.items():
            label = "Bot" if k == "bot" else "You" if k == "you" else "Copy: " + names.get(k[5:], k[5:])
            res[k] = {"label": label, "stats": TR.summary(ts), "curve": M.cumulative(ts)}
        for k in ("bot", "you"):
            res.setdefault(k, {"label": "Bot" if k == "bot" else "You", "stats": TR.summary([]), "curve": []})
        return {"sleeves": res, "book": TR.bundle(book)}

    def loop(self):
        from . import keepawake as KA
        if not self.offline:
            threading.Thread(target=self.scan_loop, daemon=True).start()
        sw = KA.SleepWatch(step=20)
        bw = KA.BatteryWatch(low=20)
        self.refresh_power()
        while True:
            self.tick()
            self.hb.beat()
            time.sleep(20)
            away = sw.check()
            if away:
                self.notify(KA.away_text(away))
            try:
                warn = bw.check(self.refresh_power())
                if warn:
                    self.notify(warn)
            except Exception:  # noqa: BLE001
                pass

    def refresh_power(self) -> dict:
        from . import keepawake as KA
        try:
            pw = KA.battery()
            pw["lid"] = bool(KA.lid_override())
            pw["keep"] = bool(S.load().get("keep_awake", True)) and KA.status().get("active", False)
            pw["mac"] = sys.platform == "darwin"
            pw["screen"] = bool(S.load().get("keep_screen")) and KA.status().get("screen", False)
            pw["easy"] = KA.can_switch_without_password()
        except Exception:  # noqa: BLE001
            pw = {"known": False}
        self.power = pw
        return pw

    def scan_loop(self):
        time.sleep(15)  # let the bot's own prices load first
        while True:
            try:
                self.scanner.run()
            except Exception as exc:  # noqa: BLE001
                print(f"(scanner: {exc})")
            time.sleep(self.scan_every)

    def write_journal(self):
        try:
            p = self.paper.status or {}
            live = self.live.status()
            el = live.get("equity_log") or []
            picks = [{"symbol": c["symbol"], "verdict": c.get("verdict")}
                     for c in self.scanner.search(view="buy")["coins"][:5]] if self.scanner.coins else []
            J.record({"paper_balance": p.get("balance"),
                      "real_balance": el[-1][1] if live.get("enabled") and el else None,
                      "positions": {x["coin"]: {k: x.get(k) for k in ("side", "entry", "stop", "label")}
                                    for x in p.get("positions", [])},
                      "prices": {c: m.get("price") for c, m in self.market.items()},
                      "market": self.market,
                      "settings": {k: v for k, v in S.load().items()
                                   if k in ("mode", "coins", "max_money", "daily_max_loss", "profit_target", "paused")},
                      "picks": picks})
        except Exception as exc:  # noqa: BLE001 - the diary must never stop the bot
            print(f"(journal: {exc})")

    def change_coins(self, b: dict) -> str:
        """Add / remove coins in one go (or switch to the default top 20). Paper trading restarts with the new
        list, because the paper account splits its money across a fixed set of coins. Runs in the background."""
        cur = S.load()["coins"]
        if b.get("top20"):
            new = list(S.TOP_COINS)
        else:
            clean = lambda xs: [str(x).upper().replace("USDT", "").strip() for x in (xs or []) if str(x).strip()]  # noqa: E731
            add, rem = clean(b.get("add")), set(clean(b.get("remove")))
            new = [c for c in cur if c not in rem] + [c for c in add if c not in cur]
        new = list(dict.fromkeys(new))
        if not new:
            raise ValueError("Keep at least one coin. Add another one first, then remove this one.")
        if len(new) > S.MAX_COINS:
            raise ValueError(f"That's {len(new)} coins. The most is {S.MAX_COINS}, because your money is split between them.")
        if new == cur:
            return "Nothing to change: those are already your coins."
        unknown = [c for c in new if c not in cur and self.scanner.coins and
                   (self.scanner.coins.get(c) or {}).get("on_bybit") is False]
        if unknown:
            raise ValueError(f"{', '.join(unknown)} isn't on Bybit, so the bot can't trade it.")
        S.set_value("coins", new)

        def apply():
            try:
                from .paper import PaperAccount
                self.paper = PaperAccount("default", offline=self.offline, reset=True)
                self.tick(force=True)
                self.notify(f"Coins changed: now trading {len(new)} ({', '.join(new[:8])}{'...' if len(new) > 8 else ''}).")
            except Exception as exc:  # noqa: BLE001
                self.notify(f"Couldn't apply the new coins: {str(exc)[:160]}")
        threading.Thread(target=apply, daemon=True).start()
        added, removed = [c for c in new if c not in cur], [c for c in cur if c not in new]
        bits = ([f"added {', '.join(added)}"] if added else []) + ([f"removed {', '.join(removed)}"] if removed else [])
        each = S.load()["max_money"] / len(new)
        return (f"Done: {' and '.join(bits) or 'coins updated'}. Now trading {len(new)} coins "
                f"(about {each:,.0f} USDT each). Simulated trading is restarting with them.")

    def assistant_snapshot(self) -> dict:
        """The facts the AI assistant gets with each question: small, no keys."""
        s = S.load()
        p = self.paper.status or {}
        live = self.live.status()
        real = bool(live.get("enabled"))
        pos = (live.get("positions") if real else p.get("positions")) or []
        keep = ("coin", "side", "qty", "price", "entry", "stop", "pnl", "pnl_pct", "guard", "leverage")
        return {"money": "real" if real else "simulated", "profile": S.profile_card(S.profile_key(s["mode"])),
                "settings": {k: s.get(k) for k in ("mode", "max_money", "risk_per_trade", "daily_max_loss", "coins")},
                "home": self.home(), "risk": self.risk_now(s, p.get("account", {}), live),
                "open_trades": [{k: t.get(k) for k in keep if k in t} for t in pos][:30],
                "trend_votes": dict(sorted((p.get("signals") or {}).items(), key=lambda kv: -abs(kv[1]))[:30]),
                "risk_guard": (p.get("guard") or {}).get("portfolio"), "next_decision": "every 4-hour candle close (UTC)"}

    def home(self) -> dict:
        s = S.load()
        p = self.paper.status or {}
        acct = p.get("account", {})
        live = self.live.status()
        el = live.get("equity_log") or []
        real = None
        if live.get("enabled") and el:
            first = el[0][1]
            ds = self.live.st.get("day_start") or el[-1][1]
            real = {"balance": el[-1][1], "total": el[-1][1] - first, "total_pct": el[-1][1] / first - 1 if first else 0,
                    "today_pct": el[-1][1] / ds - 1 if ds else 0, "today": el[-1][1] - ds}
        paper = None
        if p.get("balance") is not None:
            sm = p.get("start_money") or s["max_money"]
            tp = acct.get("today_pct") or 0
            paper = {"balance": p["balance"], "total": p["balance"] - sm, "total_pct": p["balance"] / sm - 1,
                     "today_pct": tp, "today": p["balance"] - p["balance"] / (1 + tp)}
        return {"mode": "real" if live.get("enabled") else "paper", "testnet": bool(s["live_testnet"]),
                "paper": paper, "real": real, "week": J.list_days(limit=7)}

    def activity(self) -> dict:
        """What the bot is doing right now, in plain words."""
        s = S.load()
        p = self.paper.status or {}
        coins = s["coins"]
        names = ", ".join(coins[:-1]) + (" and " if len(coins) > 1 else "") + coins[-1]
        if s["paused"]:
            return {"state": "stopped", "title": "Stopped",
                    "lines": ["Press Start to begin simulated trading " + names + "."]}
        if self.data["state"] == "loading" and p.get("balance") is None:
            return {"state": "busy", "title": "Starting", "lines": [self.doing]}
        if self.data["state"] == "error" and p.get("balance") is None:
            return {"state": "error", "title": "Waiting for prices", "lines": [self.data["text"]]}
        lines = []
        held = {x["coin"]: x for x in p.get("positions", [])}
        for c in coins:
            if c in held:
                x = held[c]
                lines.append(f"Holding a {x['side'].upper()} on {c} ({x['label']} risk), stop loss at {x['stop']:,.4g}."
                             if x.get("stop") else f"Holding a {x['side'].upper()} on {c}.")
            elif c in (p.get("signals") or {}):
                v = p["signals"][c]
                lines.append(f"Watching {c}: " + (
                    f"the trend team leans up ({v:+.2f}). It buys at a 4-hour candle close when its rules allow." if v > 0
                    else (f"the trend team leans down ({v:+.2f}). " +
                          ("Safe mode doesn't short, so it stays out." if s["mode"] == "safe" else
                           "It can short at a candle close when its rules allow.")) if v < 0
                    else "no clear trend, so it stays out."))
        for c in p.get("skipped", []):
            lines.append(f"No prices for {c}.")
        if self.scanner.state == "running":
            lines.append("Scanning the market: " + self.scanner.progress)
        live = self.live.status()
        lines.append("Real money: " + ("ON (" + ("testnet practice" if live.get("testnet") else "REAL") + ")"
                                       if live.get("enabled") else "off."))
        return {"state": "running", "title": "Running", "lines": lines}

    def refresh_market(self):
        out = {}
        for coin, df in getattr(self.paper, "_frames", {}).items():
            r = market_regime(df).iloc[-1]
            out[coin] = {"trend": r.trend, "character": r.character, "volatility": r.volatility,
                         "volume": r.volume, "price": float(df["close"].iloc[-1]),
                         "signal": self.paper._last_signals.get(coin, 0.0), "caution": bot_activity(df)}
        self.market = out

    def market_light(self):
        if not self.market:
            return {"color": "amber", "text": "Waiting for market data"}
        good = sum(m["character"] == "trending" and m["volatility"] != "high" and not m["caution"]
                   for m in self.market.values())
        bad = sum((m["character"] == "choppy" and m["volatility"] == "high") or bool(m["caution"])
                  for m in self.market.values())
        n = len(self.market)
        if good * 2 > n:
            return {"color": "good", "text": "Trending markets: good conditions for the bot's strategy"}
        if bad * 2 >= n:
            return {"color": "bad", "text": "Choppy, wild or bot-driven markets: be careful today"}
        return {"color": "amber", "text": "Mixed conditions"}

    def refresh_achievements(self):
        facts = {"paper": None, "real": None}
        log = ROOT / "paper" / "default_log.csv"
        if log.exists():
            d = pd.read_csv(log)
            facts["paper"] = A.facts_from_balances(d["time"], d["balance"],
                                                   start=self.paper.st["fixed"]["max_money"],
                                                   limit_days=tuple(self.paper.status.get("limit_days", [])))
        el = self.live.st.get("equity_log", [])
        if el and not S.load()["live_testnet"]:
            t, v = zip(*el)
            facts["real"] = A.facts_from_balances(t, v, limit_days=tuple(self.live.st.get("limit_days", [])),
                                                  kill_trips=self.live.st.get("kill_count", 0),
                                                  real_trades=self.live.st.get("real_trades", 0))
        self.achievements = A.evaluate(facts, notify=self.notify)

    # ------------------------------------------------------------ telegram
    def handle_telegram(self) -> bool:
        tg = self.paper.tg
        if not tg.enabled:
            return False
        from .telegram import parse_command
        self.paper.st["tg_offset"], msgs = tg.poll(self.paper.st.get("tg_offset", 0))
        changed = False
        for chat, text in msgs:
            cmd, args = parse_command(text)
            if not tg.chat_id:
                tg.send(f"Your chat id is {chat}. Paste it in the dashboard: Settings > Telegram.", chat)
                continue
            if chat != tg.chat_id:
                continue
            if cmd == "live":
                reply = self.live_switch(args[:1] == ["on"], " ".join(args[1:]).upper() == "CONFIRM",
                                         close=("close" in args))
                if args[:1] == ["on"] and not args[1:]:
                    reply = ("Turning on REAL-money trading. Send  /live on CONFIRM  to proceed. "
                             f"Exchange: {S.load()['live_exchange']}, "
                             f"{'TESTNET' if S.load()['live_testnet'] else 'REAL MONEY'}.")
            else:
                reply = self.paper.command(cmd, args)
            changed |= cmd in ("pause", "resume", "set", "live")
            tg.send(reply)
        self.paper.save()
        return changed

    def live_switch(self, on: bool, confirmed: bool, close=None, account: str | None = None) -> str:
        if on:
            if not confirmed:
                return "Not switched on: confirmation missing."
            from .secrets import api_keys
            if account in ("practice", "real"):
                want_practice = account == "practice"
                if not all(api_keys(practice=want_practice)):
                    return ("Add your practice (Bybit Demo) API key first: Settings > Exchange & keys." if want_practice
                            else "Add your real-money API key first: Settings > Exchange & keys.")
                S.set_value("live_testnet", "true" if want_practice else "false")
            s0 = S.load()
            if not all(api_keys(practice=s0["live_testnet"])):
                return ("Add your practice (fake-money) API key first (Settings > Exchange & keys)." if s0["live_testnet"]
                        else "Add your real-money API key first (Settings > Exchange & keys).")
            S.set_value("live_enabled", "true", confirmed=True)
            where = "PRACTICE (virtual funds on Bybit)" if S.load()["live_testnet"] else "REAL MONEY"
            self.notify(f"Real-money trading switched ON ({where}).")
            return f"Live trading ON ({where})."
        if close is not None:
            S.set_value("live_close_on_off", "true" if close else "false")
        S.set_value("live_enabled", "false")
        return "Live trading OFF."

    def test_key(self, practice: bool) -> str:
        """Connect with one saved key and explain in plain words what Bybit says. Places no trades."""
        from .broker import BybitBroker
        from .secrets import api_keys
        s = S.load()
        key, sec = api_keys(practice=practice)
        if not key or not sec:
            return "No key saved there yet."
        where = ("Bybit EU" if s["live_exchange"] == "bybit_eu" else "Bybit") + (
            (" demo trading" if s.get("live_practice", "demo") == "demo" else " testnet") if practice else " (real money)")
        try:
            b = BybitBroker(key, sec, testnet=practice, eu=s["live_exchange"] == "bybit_eu", market="spot",
                            practice=s.get("live_practice", "demo"))
            kc = b.check(s["coins"])
            eq = b.equity(s["coins"])
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            hint = ""
            if "10003" in msg or "API key is invalid" in msg or "apiKey" in msg:
                hint = (" This usually means the key was made for a different place: check Exchange (Bybit vs Bybit EU)"
                        + (" and Practice type (demo vs testnet)." if practice else "."))
            elif "10010" in msg or "IP" in msg:
                hint = " Your key is locked to a different IP address than this computer's."
            return f"Couldn't connect to {where}: {msg[:160]}.{hint}"
        if kc.problems:
            return f"Connected to {where}, but this key is refused: " + " ".join(kc.problems)
        extra = (" " + " ".join(kc.warnings)) if kc.warnings and not practice else ""
        return f"Key works on {where}. Balance: {eq:,.2f} USDT.{extra}"

    # ------------------------------------------------------------ dashboard data
    def status(self) -> dict:
        s = S.load()
        from .secrets import api_keys, mask
        key, sec = api_keys(practice=s["live_testnet"])
        rk, rs = api_keys()
        pk, ps = api_keys(practice=True)
        acct = self.paper.status.get("account", {})
        live = self.live.status()
        lim = s["daily_max_loss"] / 100
        def light(pct, halted=False):
            if pct is None:
                return "amber"
            if halted or pct <= -0.5 * lim:
                return "bad"
            return "good" if pct > 0.0005 else ("amber" if pct > -0.0005 or pct > -0.5 * lim else "bad")
        live_today = None
        el = live.get("equity_log") or []
        if el:
            ds = self.live.st.get("day_start") or el[-1][1]
            live_today = el[-1][1] / ds - 1 if ds else None
        safe = {k: v for k, v in s.items() if not k.startswith("telegram")}
        safe["telegram_set"] = bool(s["telegram_token"])
        safe["telegram_chat_id"] = s["telegram_chat_id"]
        return {"settings": safe, "top_coins": S.TOP_COINS, "explain": {k: v[1] for k, v in S.SETTINGS.items()},
                "ui": load_ui(), "version": __version__, "label": __label__, "update": U.status(),
                "presets": sorted(_read_json(PRESETS_FILE, {})), "preset_data": _read_json(PRESETS_FILE, {}),
                "paper": self.paper.status, "live": live, "ai": self.ai.status(), "health": self.health(),
                "today": {"paper": {"pct": acct.get("today_pct"), "light": light(acct.get("today_pct"))},
                          "live": {"pct": live_today, "light": light(live_today, live.get("halted_today"))}},
                "market": self.market, "market_light": self.market_light(),
                "calendar": self.calendar(), "achievements": self.achievements,
                "power": getattr(self, "power", None),
                "notes": list(self.notes), "keys": {"set": bool(key and sec), "key": mask(key) if key else "",
                         "real": {"set": bool(rk and rs), "key": mask(rk) if rk else ""},
                         "practice": {"set": bool(pk and ps), "key": mask(pk) if pk else ""}},
                "copy": {a: {k: v for k, v in c.items() if k != "seen"} for a, c in copytrade.load().items()},
                "research": self.research_state, "data": self.data,
                "activity": self.activity(), "feeds": feeds.snapshot(), "home": self.home(),
                "server_time": time.time(),
                "scan": {"updated": self.scanner.updated, "state": self.scanner.state,
                         "progress": self.scanner.progress, "count": len(self.scanner.coins)}, "confirm_word": CONFIRM_WORD,
                "profiles": {k: S.profile_card(k) for k in S.PROFILES}, "risk": self.risk_now(s, acct, live),
                "tune": {**load_tuned(), "running": getattr(self, "_tuning", False),
                         "progress": getattr(self, "_tune_msg", "")}}

    def risk_now(self, s: dict, acct: dict, live: dict) -> dict:
        """What is at risk right now, for the top-bar chip and the risk panel.
        Money is split evenly between coins, so the per-trade risk is a % of
        each coin's share; if every stop hit at once you'd lose about that %
        of the whole account (plus fees)."""
        prof = S.profile_from(s)
        n = max(1, len(s["coins"]))
        real = bool(live.get("enabled"))
        if real:
            pos = live.get("positions") or []
            bal = float((live.get("equity_log") or [[0, s["max_money"]]])[-1][1] or 0)
            in_trades = sum(abs(t.get("qty", 0)) * t.get("price", 0) for t in pos)
            at_risk = sum(abs(t.get("qty", 0)) * abs(t.get("price", 0) - t["stop"]) if t.get("stop")
                          else abs(t.get("qty", 0)) * t.get("price", 0) for t in pos)
            no_stop = sum(1 for t in pos if not t.get("stop"))
        else:
            pos = self.paper.status.get("positions") or []
            bal = float(acct.get("balance") or s["max_money"])
            in_trades = float(acct.get("in_trades") or 0)
            at_risk = float(acct.get("at_risk") or 0)
            no_stop = sum(1 for t in pos if not t.get("stop"))
        money = min(float(s["max_money"]), bal) if bal > 0 else float(s["max_money"])
        share = money / n
        rate = getattr(self, "_eur", None)
        if time.time() - getattr(self, "_eur_at", 0) >= 900:
            threading.Thread(target=self.eur_rate, daemon=True).start()
        from .riskguard import limits_for
        cap = limits_for(prof.name).heat_cap
        # every coin in a trade and every stop hit at once; the risk guard's heat cap (allowing for coins
        # that move together, roughly 0.9 of the plain sum) keeps it below the profile's own number
        full_pct = min(prof.risk_per_trade, cap / 0.9) if cap > 0 else prof.risk_per_trade
        full = full_pct * money
        return {"key": prof.name, "label": S.PROFILE_LABELS.get(prof.name, prof.name), "where": ("practice" if live.get("testnet") else "real") if real else "simulated",
                "coins": n, "share": share, "balance": bal, "money": money,
                "per_trade_pct": prof.risk_per_trade, "per_trade": prof.risk_per_trade * share,
                "per_trade_account_pct": prof.risk_per_trade / n,
                "open": len(pos), "in_trades": in_trades, "exposure": in_trades / bal if bal > 0 else 0.0,
                "at_risk": at_risk, "at_risk_pct": at_risk / bal if bal > 0 else 0.0, "no_stop": no_stop,
                "worst_full": full, "worst_full_pct": full_pct, "guard_capped": full_pct < prof.risk_per_trade - 1e-9,
                "daily_cap_pct": prof.daily_loss_limit, "daily_cap": prof.daily_loss_limit * money,
                "max_leverage": prof.max_leverage, "eur": rate,
                "guard": (live.get("guard") if real else self.paper.status.get("guard")) or {}}

    def health(self) -> dict:
        """Plain-English self-check shown on the Bot status page."""
        self.drain_repairs()
        bdir = S.SETTINGS_FILE.with_name("settings_backups")
        up = U.status()
        now = time.time()
        if now - getattr(self, "_wd_at", 0) > 60:
            self._wd, self._wd_at = SH.watchdog_status(), now
        wd = self._wd
        free = SH.disk_free(ROOT)
        logs_mb = sum(f.stat().st_size for f in (ROOT / "logs").glob("*.log*")) / 1024 ** 2 if (ROOT / "logs").exists() else 0
        live_on = S.load()["live_enabled"]
        pend = SH.pending_update(ROOT)
        items = [
            {"name": "Watchdog", "ok": wd["on"], "key": "watchdog", "on": wd["on"], "supported": wd["supported"],
             "text": "On: restarts the bot after a crash or freeze, and starts it when you log in" if wd["on"]
             else "Off: turn it on so the bot restarts by itself if anything goes wrong"},
            {"name": "Real-money safety", "ok": (not self.live.hold) or not live_on,
             "text": ("Real-money trading is off" if not live_on else
                      "Checks passed. Open trades have their stop losses on the exchange" if not self.live.hold else
                      "Holding new real trades: " + self.gate["text"])},
            {"name": "Disk space", "ok": free < 0 or free > 2 * 1024 ** 3,
             "text": f"{free / 1024 ** 3:.1f} GB free, logs {logs_mb:.1f} MB (rotated automatically)" if free >= 0 else "Unknown"},
            {"name": "Settings file", "ok": S.SETTINGS_FILE.exists(),
             "text": f"{len(list(bdir.glob('settings-*.toml'))) if bdir.exists() else 0} daily backups kept"},
            {"name": "Update check", "ok": not up.get("error"), "text": up.get("error") or "Working"},
            {"name": "Prices", "ok": (self.data or {}).get("state") == "ok", "text": (self.data or {}).get("text", "")[:120]},
            {"name": "AI practice", "ok": self.ai.state in ("ok", "idle", "working"), "text": self.ai.error or self.ai.state},
        ]
        if live_on:
            items.insert(2, {"name": "Exchange link", "ok": self.live.net_fails == 0 and self.live.broker is not None,
                             "text": self.live.status_msg[:120]})
        if R.enabled():
            last = self.phone_state.get("last")
            items.append({"name": "Phone link", "ok": last != "down",
                          "text": {"down": "Down: open the Tailscale app; it reconnects by itself",
                                   "fixed": "Had dropped; reconnected"}.get(last, "Working")})
        if pend:
            items.append({"name": "New version", "ok": True, "text": f"Version {pend.get('to')} is being checked"})
        elif up.get("rolled_back"):
            items.append({"name": "New version", "ok": True,
                          "text": f"Version {up['rolled_back']} failed its check and was undone; waiting for a fixed one"})
        reps = [("✓ " if e.get("ok") else "✕ ") + e.get("t", "")[5:16] + " " + e["text"] for e in SH.recent(8, ROOT)]
        return {"items": items, "repairs": reps}

    def calendar(self):
        out = {}
        log = ROOT / "paper" / "default_log.csv"
        if log.exists():
            d = pd.read_csv(log)
            s = pd.Series(d["balance"].values, index=pd.to_datetime(d["time"], utc=True)).resample("1D").last().dropna()
            prev = pd.concat([pd.Series([self.paper.st["fixed"]["max_money"]]), s]).values[:-1]
            out["paper"] = {k.strftime("%Y-%m-%d"): float(v / p - 1) for k, v, p in zip(s.index, s.values, prev)}
        el = self.live.st.get("equity_log", [])
        if el:
            t, v = zip(*el)
            s = pd.Series(v, index=pd.to_datetime(list(t), utc=True)).resample("1D").last().dropna()
            ch = s.pct_change().dropna()
            out["live"] = {k.strftime("%Y-%m-%d"): float(x) for k, x in ch.items()}
        return out


# ------------------------------------------------------------------ web server

def make_handler(app: App, token: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (
                json.dumps(body, default=str).encode() if ctype == "application/json" else body.encode())
            gz = len(data) > 1400 and "gzip" in (self.headers.get("Accept-Encoding") or "") and not ctype.startswith("image/")
            if gz:  # much faster on the phone over Tailscale
                import gzip
                data = gzip.compress(data, 5)
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("" if ctype.startswith("image/") else "; charset=utf-8"))
            self.send_header("Cache-Control", "max-age=86400" if ctype.startswith("image/") else "no-store")
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            if not R.host_allowed(self.headers.get("Host") or ""):
                return False
            if self._phone():
                d = R.load()
                if not d.get("enabled"):
                    return False
                who = self.headers.get("Tailscale-User-Login") or ""
                if d.get("login") and who and who != d["login"]:
                    return False  # someone else on a shared Tailscale network
            return True

        def _phone(self):
            return R.is_phone_request(self.headers)

        def _origin(self):
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host, f"https://{host}"

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "local only"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path in STATIC:
                f, ctype = STATIC[u.path]
                return self._send(200, f.read_bytes(), ctype)
            if u.path == "/manifest.webmanifest":
                return self._send(200, json.dumps(MANIFEST), "application/manifest+json")
            if u.path == "/api/awake":
                from . import keepawake as KA
                import sys as _sys
                s = S.load()
                return self._send(200, {"keep": KA.status(), "on": bool(s.get("keep_awake", True)),
                                        "battery": KA.battery(), "lid": KA.lid_override(),
                                        "lid_easy": KA.can_switch_without_password(),
                                        "watchdog": KA.watch_status(), "url_set": bool(s.get("watchdog_url")),
                                        "platform": "mac" if _sys.platform == "darwin" else "windows" if os.name == "nt" else "other"})
            if u.path == "/api/net":
                from . import netmeter as NM
                return self._send(200, NM.snapshot())
            if u.path == "/api/push":
                from . import push as PUSH
                d = PUSH.load()
                return self._send(200, {"key": PUSH.public_key(), "devices": PUSH.devices(), "on": d.get("on", True)})
            if u.path == "/api/remote":
                if self._phone():
                    return self._send(403, {"error": "Change phone access on your computer."})
                st = R.status()
                st["tailscale"] = R.tailscale_state()
                st["qr"] = R.qr_svg(st["url"]) if st["url"] else ""
                return self._send(200, st)
            if u.path == "/api/profile":
                from . import profile as P
                from . import trades as TR
                return self._send(200, P.build(getattr(app, "achievements", None),
                                               TR.summary(getattr(app.paper, "trade_book", []))))
            if u.path == "/api/deposit":
                return self._send(200, getattr(app, "_last_deposit", {}))
            if u.path == "/api/wallet":
                mode = q.get("mode", "paper")
                rate = app.eur_rate()
                if mode == "real":
                    lt = app.live
                    s = lt.settings()
                    if not (s["live_enabled"] and lt.broker):
                        return self._send(200, {"mode": "real", "ready": False, "eur": rate,
                                                "exchange": s["live_exchange"], "testnet": s["live_testnet"]})
                    try:
                        rows = lt.broker.balances()
                    except Exception as exc:  # noqa: BLE001
                        return self._send(200, {"mode": "real", "ready": True, "error": str(exc)[:200], "eur": rate})
                    return self._send(200, {"mode": "real", "ready": True, "rows": rows, "eur": rate,
                                            "exchange": s["live_exchange"], "testnet": s["live_testnet"],
                                            "total": sum(r["usdt"] for r in rows)})
                w = M.load_paper()
                hold = []
                for coin, h in w["holdings"].items():
                    try:
                        px = M.live_price(coin)
                    except Exception:  # noqa: BLE001
                        px = h["entry"]
                    hold.append({"coin": coin, "qty": h["qty"], "price": px, "usdt": h["qty"] * px,
                                 "entry": h["entry"], "stop": h.get("stop", 0)})
                bot_bal = (app.paper.status or {}).get("balance")
                return self._send(200, {"mode": "paper", "eur": rate, "you": {"cash": w["cash"], "start": w["start"],
                                        "holdings": hold, "total": w["cash"] + sum(h["usdt"] for h in hold)},
                                        "bot": {"total": bot_bal, "start": (app.paper.status or {}).get("start_money")}})
            if u.path == "/api/tips":
                coin = q.get("coin", "").upper()
                mode = q.get("mode", "paper")
                usdt = float(q.get("usdt") or 0)
                stop = float(q.get("stop") or 0) or None
                try:
                    if mode == "real" and app.live.broker:
                        value = app.live.broker.equity(S.load()["coins"])
                        trades = [t for t in app.sleeves("real")["book"]["closed"] if t.get("sleeve") == "you"]
                    else:
                        w = M.load_paper()
                        value = M.paper_value(w)
                        trades = M.paper_trades()
                except Exception:  # noqa: BLE001
                    value, trades = 0.0, []
                today = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
                mine = [t for t in trades if t.get("sleeve", "you") == "you"]
                n_today = sum(1 for t in mine if str(t.get("opened", "")).startswith(today))
                losses = [t for t in mine if not t.get("open") and t.get("closed") and t["pnl"] < 0]
                last_loss = None
                if losses:
                    last = max(losses, key=lambda t: t["closed"])
                    last_loss = (pd.Timestamp.now(tz="UTC") - pd.Timestamp(last["closed"])).total_seconds() / 60
                sc = app.scanner.coins.get(coin, {}) if hasattr(app.scanner, "coins") else {}
                lean = (app.paper.status or {}).get("signals", {}).get(coin)
                if lean is None:
                    lean = sc.get("score")
                acct = (app.paper.status or {}).get("account") or {}
                return self._send(200, {"tips": M.tips(coin, usdt, value, stop_pct=stop, change24=sc.get("change24"),
                                                       bot_lean=lean, trades_today=n_today, last_loss_minutes=last_loss,
                                                       loss_used_pct=100 * float(acct.get("limit_used") or 0)),
                                        "glossary": M.GLOSSARY, "wallet": value})
            if u.path == "/api/assistant":
                return self._send(200, app.assistant.state())
            if u.path == "/api/reality":
                from . import reality
                cur = S.load()
                return self._send(200, reality.bundle(cur["mode"], cur["coins"]))
            if u.path == "/api/sleeves":
                return self._send(200, app.sleeves(q.get("mode", "paper")))
            if u.path == "/api/copying":
                from . import trades as TR
                cfg = copytrade.load()
                sl = app.sleeves("real")["sleeves"]
                rows = []
                for addr, c in cfg.items():
                    k = "copy:" + addr[:8]
                    rows.append({"address": addr, "name": c.get("name") or addr[:8], "enabled": c.get("enabled"),
                                 "allocation_pct": c.get("allocation_pct", 10),
                                 "budget": S.load()["max_money"] * c.get("allocation_pct", 10) / 100,
                                 **(sl.get(k) or {"stats": TR.summary([]), "curve": []})})
                return self._send(200, {"traders": rows, "live": bool(S.load()["live_enabled"])})
            if u.path == "/api/trades":
                from . import trades as TR
                if q.get("mode") == "real":
                    try:
                        pos = app.live.status().get("positions", [])
                    except Exception:  # noqa: BLE001
                        pos = []
                    book = TR.from_orders(app.live.dir / "orders.csv", getattr(app.paper, "_frames", {}), pos)
                else:
                    book = getattr(app.paper, "trade_book", [])
                return self._send(200, TR.bundle(book))
            if u.path == "/api/faceid/challenge":
                d = R.load()
                host, _ = self._origin()
                return self._send(200, {"challenge": R.new_challenge(), "rp": host,
                                        "ids": [k["id"] for k in d.get("passkeys") or [] if k.get("rp") == host]})
            if u.path == "/api/hello":  # lets a newer launcher recognise and replace this server
                return self._send(200, {"app": "trading-bot", "version": __version__, "pid": os.getpid(),
                                        "folder": str(ROOT)})
            if u.path == "/":
                html = (DASHBOARD_HTML.read_text(encoding="utf-8").replace("__TOKEN__", token)
                        .replace("__VERSION__", __version__).replace("__LABEL__", __label__).replace("__PHONE__", "1" if self._phone() else ""))
                return self._send(200, html, "text/html")
            if u.path == "/report":
                f = ROOT / "reports" / "report.html"
                return self._send(200, f.read_bytes() if f.exists() else b"Run the tests first (Results panel).",
                                  "text/html")
            if self.headers.get("X-Token") != token:
                return self._send(403, {"error": "bad token"})
            try:
                if u.path == "/api/status":
                    _seen_client()
                    return self._send(200, app.status())
                if u.path == "/api/traders":
                    from .traders import top_traders
                    return self._send(200, {"traders": top_traders(window=q.get("window", "month"))})
                if u.path == "/api/trader":
                    from .traders import trader_profile
                    prof = trader_profile(q["address"])
                    s = S.load()
                    prev = copytrade.preview(prof, float(q.get("alloc", 10)), s, S.profile_from(s))
                    return self._send(200, {"profile": prof, "preview": prev})
                if u.path == "/api/scan":
                    syms = [x for x in q.get("symbols", "").split(",") if x.strip()] if "symbols" in q else None
                    d = q.get("dir")
                    return self._send(200, app.scanner.search(q.get("q", ""), q.get("view", "all"),
                                                              q.get("sort", "score"), symbols=syms,
                                                              desc=None if d not in ("asc", "desc") else d == "desc"))
                if u.path == "/api/market":
                    from . import market as MK
                    return self._send(200, MK.view(q.get("coin", "BTC"), q.get("tf", "1h"), q.get("parts", "all")))
                if u.path == "/api/coin":
                    try:
                        coin = app.scanner.coin(q["symbol"])
                        ai = ((app.ai.view or {}).get("coins") or {}).get(coin["symbol"])
                        return self._send(200, {"coin": coin, "ai": ai, "trading": coin["symbol"] in S.load()["coins"]})
                    except Exception as exc:  # noqa: BLE001
                        return self._send(200, {"error": f"Couldn't get daily prices for {q.get('symbol')}: {str(exc)[:120]}"})
                if u.path == "/api/journal":
                    return self._send(200, {"days": J.list_days()})
                if u.path == "/api/day":
                    d = J.load_day(q.get("date", "")) or J.new_day(q.get("date", ""))
                    return self._send(200, {"day": d, "outline": J.outline(d), "opinion": J.opinion(d)})
                if u.path == "/api/crowd":
                    from .traders import crowd_view, top_traders
                    return self._send(200, {"crowd": crowd_view(top_traders(), S.load()["coins"])})
            except Exception as exc:
                from .net import reason
                print(f"(trader data error: {exc!r})")
                return self._send(200, {"error": f"Couldn't reach Hyperliquid ({reason(exc)}). "
                                                 "Try Refresh in a minute."})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-Token") != token:
                return self._send(403, {"error": "forbidden"})
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            p = urlparse(self.path).path
            try:
                if self._phone():
                    if p in R.COMPUTER_ONLY:
                        raise ValueError("For safety, change this on your computer.")
                    if (p in R.NEEDS_FACE_ID and (p != "/api/live" or body.get("on"))) or \
                            (p == "/api/manual" and body.get("mode") == "real" and body.get("action") == "buy"):
                        R.authorize(body, self.headers)
                if p == "/api/faceid/register":
                    if not self._phone():
                        raise ValueError("Set up Face ID from your phone.")
                    if not R.check_pin((body.get("auth") or {}).get("pin")):
                        raise ValueError("Wrong PIN. (Set your phone PIN on the computer first.)")
                    host, origin = self._origin()
                    R.register_passkey(body, origin, host, body.get("device", "iPhone"))
                    return self._send(200, {"ok": True, "message": "Face ID is set up. You'll use it to confirm big changes."})
                msg = self.post(p, body)
                return self._send(200, {"ok": True, **msg} if isinstance(msg, dict) else {"ok": True, "message": msg})
            except ValueError as exc:
                return self._send(200, {"ok": False, "message": str(exc)})
            except Exception as exc:  # noqa: BLE001  (never leave a button silent)
                print(f"(error on {p}: {exc!r})")
                return self._send(200, {"ok": False, "message": f"✕ That didn't work: {str(exc)[:200] or type(exc).__name__}"})

        def post(self, p, b):
            if p == "/api/settings":
                skip = {"live_enabled", "mode"}
                msgs = []
                if "mode" in b and S.profile_key(str(b["mode"])) != S.load()["mode"]:
                    msgs.append("✓ " + S.apply_profile(str(b["mode"])))
                    skip |= {"daily_max_loss", "risk_per_trade", "kill_switch"}  # the new profile's limits win
                msgs += [S.set_value(k, v if isinstance(v, list) else str(v)) for k, v in b.items()
                         if k not in skip]
                app.tick(force=True)
                return " ".join(m.split(".")[0] for m in msgs)
            if p == "/api/tune":
                if getattr(app, "_tuning", False):
                    return "The auto-tuner is already running. Results in about an hour."
                def _run():
                    from .tune import tune
                    app._tuning = True
                    try:
                        out = tune(log=lambda m: setattr(app, "_tune_msg", m))
                        n = sum(v["accepted"] for v in out["profiles"].values())
                        app.notify(f"✓ Auto-tune finished: better settings found for {n} of 4 risk profiles.")
                    except Exception as exc:  # noqa: BLE001
                        app.notify(f"✕ Auto-tune failed: {str(exc)[:150]}")
                    finally:
                        app._tuning = False
                threading.Thread(target=_run, daemon=True).start()
                return "✓ Auto-tune started. It tests 54 settings per profile on 8 coins; results in about an hour."
            if p == "/api/panic":
                # one tap: close real trades, switch real money off, pause the bot
                S.set_value("live_close_on_off", "true")
                S.set_value("live_enabled", "false")
                S.set_value("paused", "true")
                app.notify("PANIC BUTTON pressed: real-money trading OFF, trades closing, bot paused.")
                app.tick(force=True)
                return "Stopped everything: real trading is off, trades are closing, the bot is paused."
            if p == "/api/ai":
                if b.get("action") == "refresh":
                    app.ai.step_async(S.load()["coins"], force=True)
                    return "Refreshing the AI's view..."
                raise ValueError("Unknown action.")
            if p == "/api/live":
                if b.get("action") == "check":  # read-only: connect with that key and report the balance
                    return app.test_key(b.get("account") == "practice")
                if b.get("on"):
                    kw = {"account": b["account"]} if b.get("account") in ("practice", "real") else {}
                    return app.live_switch(True, str(b.get("confirm", "")).strip().upper() == CONFIRM_WORD, **kw)
                return app.live_switch(False, False, close=bool(b.get("close")))
            if p == "/api/scan":
                if app.scanner.state == "running":
                    return "Already scanning."
                threading.Thread(target=lambda: app.scanner.run(), daemon=True).start()
                return "Scanning the market (about a minute)."
            if p == "/api/retry":
                app.retry_at, app.last_bar = 0.0, None
                app.data = {"state": "loading", "text": "Trying again..."}
                threading.Thread(target=app.tick, daemon=True).start()
                return "Trying again."
            if p == "/api/rate":
                J.set_rating(str(b.get("date", "")), b.get("stars"), str(b.get("note", "")))
                return "Saved your rating." if int(b.get("stars") or 0) else "Rating cleared."
            if p == "/api/pause":
                S.set_value("paused", "true"); app.tick(force=True)
                return "Bot paused. Its trades are closed and it won't open new ones until you press Resume."
            if p == "/api/resume":
                S.set_value("paused", "false"); app.tick(force=True)
                return "Bot resumed. It checks the market every 4 hours."
            if p == "/api/watchdog":
                return SH.watchdog_install(ROOT) if b.get("on") else SH.watchdog_remove(ROOT)
            if p == "/api/quit":
                SH.request_stop(ROOT)  # the supervisor must not start it again until you open it
                SH.mark_clean(ROOT)
                try:
                    app.paper.save()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    from . import keepawake as KA
                    if S.load().get("watchdog_url"):
                        KA.ping(S.load()["watchdog_url"], "/fail", timeout=4)  # tell the watchdog right away
                except Exception:  # noqa: BLE001
                    pass
                threading.Timer(1.0, lambda: os._exit(0)).start()
                return "The bot is shutting down. Open it again with Start Trading Bot."
            if p == "/api/keys":
                practice = b.get("slot") == "practice"
                if b.get("action") == "test":
                    return app.test_key(practice)
                key, sec = str(b.get("key", "")).strip(), str(b.get("secret", "")).strip()
                if not key or not sec:
                    raise ValueError("Paste both the API key and the secret.")
                from .secrets import save_keys
                save_keys(key, sec, practice=practice)
                app.live.broker = None  # reconnect with the new key
                return ("Practice key" if practice else "Real-money key") + " saved on this computer only. Press Test to check it."
            if p == "/api/assistant":
                act = b.get("action")
                if act == "key":
                    return app.assistant.save_key(str(b.get("key", "")))
                if act == "reset":
                    return app.assistant.reset()
                if act == "ask":
                    r = app.assistant.ask(str(b.get("q", "")), app.assistant_snapshot())
                    return {"message": "✓", **r}
                raise ValueError("Unknown action.")
            if p == "/api/telegram":
                if b.get("token"):
                    S.set_value("telegram_token", b["token"])
                if b.get("chat_id") is not None:
                    S.set_value("telegram_chat_id", str(b["chat_id"]))
                return "Telegram settings saved."
            if p == "/api/update":
                a = b.get("action")
                if a == "token":
                    if R.is_phone_request(self.headers):
                        raise ValueError("For safety, change this on your computer.")
                    U.set_token(b.get("token"))
                    st = U.check(force=True)
                    return st["error"] or ("Update available: version " + st["latest"] if st["available"]
                                           else "Key saved. You're on the latest version.")
                if a == "auto":
                    on = bool(b.get("on"))
                    U.set_auto(on)
                    return ("✓ Auto-updates on: new versions install by themselves, never in the 10 minutes after a 4-hour candle closes."
                            if on else "✓ Auto-updates off: you'll see an \"Update available\" button instead.")
                if a == "check":
                    st = U.check(force=True)
                    return st["error"] or ("Version " + st["latest"] + " is ready." if st["available"]
                                           else "You're on the latest version.")
                if a == "install":
                    new = U.update_now()
                    threading.Timer(1.5, U.restart).start()
                    lab = U.status().get("latest_label") or f"build {new}"
                    return f"Updated to {lab}. Restarting the bot (about 10 seconds)..."
                raise ValueError("Unknown action.")
            if p == "/api/manual":
                a, mode, coin = b.get("action"), b.get("mode", "paper"), str(b.get("coin", "")).upper().strip()
                if not coin.isalnum() or len(coin) > 15:
                    raise ValueError("Pick a coin first.")
                stop = float(b.get("stop_pct") or 0) or None
                if stop is not None and not 0.5 <= stop <= 50:
                    raise ValueError("Set the stop loss between 0.5% and 50% below the price.")
                if mode == "real":
                    with app.lock:
                        if a == "buy":
                            return M.real_buy(app.live, coin, float(b.get("usdt") or 0), stop)
                        if a == "sell":
                            return M.real_sell(app.live, coin, float(b.get("fraction") or 1))
                else:
                    if a == "buy":
                        return M.paper_buy(coin, float(b.get("usdt") or 0), stop)
                    if a == "sell":
                        t = M.paper_sell(coin, float(b.get("fraction") or 1))
                        return f"Sold {coin}: {t['pnl']:+,.2f} USDT ({t['pnl_pct']:+.1%})."
                    if a == "reset":
                        M.save_paper(M.load_paper(Path("/nonexistent/x.json")))
                        return "✓ Your simulated wallet starts again with 1,000 virtual USDT."
                raise ValueError("Unknown action.")
            if p == "/api/deposit":
                lt = app.live
                if not lt.broker:
                    raise ValueError("Switch to Real and add your exchange key first.")
                coin = str(b.get("coin", "USDT")).upper()
                try:
                    d = lt.broker.deposit_address(coin, b.get("network") or None)
                except Exception as exc:  # noqa: BLE001
                    raise ValueError("Your exchange didn't share a deposit address through the API "
                                     f"({str(exc)[:120]}). Use the Bybit app: Assets > Deposit.") from None
                app._last_deposit = {**d, "qr": R.qr_svg(d["address"]) if d.get("address") else ""}
                return "ok"
            if p == "/api/net":
                from . import netmeter as NM
                if not NM.start_test():
                    return "A speed test is already running. Results in a few seconds."
                return "Speed test started. It takes about 15 seconds."
            if p == "/api/awake":
                from . import keepawake as KA
                a = b.get("action")
                if a == "keep":
                    on = bool(b.get("on"))
                    S.set_value("keep_awake", "true" if on else "false")
                    st = KA.start(on, bool(S.load().get("keep_screen")))
                    app.refresh_power()
                    if not on:
                        return "Okay. Your computer may sleep again, and the bot stops while it sleeps."
                    if not st["active"]:
                        raise ValueError(f"Couldn't keep this computer awake: {st['error'] or 'unknown reason'}.")
                    return "Your computer now stays awake while the bot runs."
                if a == "screen":
                    on = bool(b.get("on"))
                    S.set_value("keep_screen", "true" if on else "false")
                    if not S.load().get("keep_awake", True):
                        S.set_value("keep_awake", "true")
                    st = KA.start(True, on)
                    app.refresh_power()
                    if not st["active"]:
                        raise ValueError(f"Couldn't change it: {st['error'] or 'unknown reason'}.")
                    return ("Your screen now stays on while the bot runs. It uses more battery, so plug in when you can."
                            if on else "Okay. Your screen can turn off again; the bot keeps running.")
                if a == "lid":
                    on = bool(b.get("on"))
                    if on and not S.load().get("keep_awake", True):
                        S.set_value("keep_awake", "true")
                        KA.start(True, bool(S.load().get("keep_screen")))
                    ok, err = KA.set_lid_override(on, allow_prompt=not self._phone())
                    if not ok:
                        raise ValueError(err or "macOS didn't accept the change.")
                    app.refresh_power()
                    return ("Done. Your Mac now stays awake even with the lid closed, on battery too. "
                            "Don't put it in a bag while this is on, and keep an eye on the battery."
                            if on else "Done. Your Mac sleeps normally again when you close the lid.")
                if a in ("watchdog", "test"):
                    url = str(b.get("url", S.load().get("watchdog_url", ""))).strip() if a == "watchdog" else S.load().get("watchdog_url", "")
                    if a == "watchdog" and not url:
                        S.set_value("watchdog_url", "")
                        return "Watchdog removed."
                    if "hc-ping.com" not in url and "healthchecks" not in url and a == "watchdog" and not b.get("any"):
                        raise ValueError("That doesn't look like a healthchecks.io ping link. It looks like https://hc-ping.com/…")
                    ok, err = KA.ping(url)
                    if not ok:
                        raise ValueError(f"The watchdog didn't answer: {err}. Check the link and your internet.")
                    if a == "watchdog":
                        S.set_value("watchdog_url", url)
                    return "Watchdog connected. healthchecks.io now hears from the bot every 5 minutes and alerts your phone if it stops."
                raise ValueError("Unknown action.")
            if p == "/api/push":
                from . import push as PUSH
                a = b.get("action")
                if a == "subscribe":
                    n = PUSH.subscribe(b.get("sub") or {}, str(b.get("device") or ("iPhone" if self._phone() else "Computer")))
                    r = PUSH.send("Trading Bot", "Alerts are on. You'll get a note when the bot trades or something needs you.")
                    return (f"Alerts are on for this device ({n} device{'s' if n != 1 else ''} in total). A test alert is on its way."
                            if r["sent"] else "Alerts are saved, but the test alert didn't arrive yet. Check that notifications are allowed.")
                if a == "unsubscribe":
                    PUSH.unsubscribe(b.get("endpoint"))
                    return "Alerts are off for this device." if b.get("endpoint") else "Alerts are off on all devices."
                if a == "test":
                    r = PUSH.send("Trading Bot", "Test alert: this is how trade alerts look.")
                    if not PUSH.load().get("subs"):
                        raise ValueError("No device has alerts turned on yet.")
                    return f"Test alert sent to {r['sent']} device(s)." if r["sent"] else "The test alert couldn't be delivered. Turn alerts off and on again on that device."
                raise ValueError("Unknown action.")
            if p == "/api/remote":
                a = b.get("action")
                if a == "enable":
                    try:
                        d = R.enable(PORT)
                    except R.NeedsApproval as exc:
                        if not self._phone():
                            try:
                                import webbrowser
                                webbrowser.open(exc.link)
                            except Exception:  # noqa: BLE001
                                pass
                        raise ValueError(f"{exc} Link: {exc.link}") from None
                    except RuntimeError as exc:
                        raise ValueError(str(exc)) from None
                    return f"Phone access is on at https://{d['hostname']}. Scan the QR code with your iPhone."
                if a == "disable":
                    R.disable(PORT)
                    return "Phone access is off."
                if a == "pin":
                    R.set_pin(b.get("pin"))
                    return "Phone PIN saved."
                if a == "forget_faceid":
                    d = R.load(); d["passkeys"] = []; R.save(d)
                    return "Face ID removed. Set it up again from your phone."
                raise ValueError("Unknown action.")
            if p == "/api/ui":
                cur = {**_read_json(UI_FILE, {})}
                if "accent" in b and b["accent"] != load_ui()["accent"]:
                    cur["accent_picked"] = True
                cur.update({k: v for k, v in b.items() if k in UI_DEFAULTS})
                safeio.write_json(UI_FILE, cur)
                return "Saved."
            if p == "/api/profile":
                if b.get("action") == "reset":
                    return S.set_custom(b.get("key", ""), {})
                return S.set_custom(b.get("key", ""), b.get("values") or {})
            if p == "/api/presets":
                pr = _read_json(PRESETS_FILE, {})
                name = str(b.get("name", "")).strip()[:40]
                if not name:
                    raise ValueError("Give the preset a name.")
                keys = ["mode", "coins", "max_money", "daily_max_loss", "profit_target", "risk_per_trade",
                        "kill_switch", "basket", "basket_share"]
                if b.get("action") == "save":
                    s = S.load(); pr[name] = {k: s[k] for k in keys}
                elif b.get("action") == "load":
                    if name not in pr:
                        raise ValueError("No such preset.")
                    for k, v in pr[name].items():
                        S.set_value(k, v if isinstance(v, list) else str(v))
                    app.tick(force=True)
                elif b.get("action") == "delete":
                    pr.pop(name, None)
                elif b.get("action") == "rename":
                    new = str(b.get("new_name", "")).strip()[:40]
                    if name not in pr:
                        raise ValueError("No such preset.")
                    if not new:
                        raise ValueError("Give the preset a new name.")
                    if new != name and new in pr:
                        raise ValueError(f"There's already a preset called '{new}'.")
                    pr[new] = pr.pop(name)
                    safeio.write_json(PRESETS_FILE, pr)
                    return f"✓ Preset renamed to '{new}'."
                elif b.get("action") == "edit":
                    if name not in pr:
                        raise ValueError("No such preset.")
                    vals = b.get("values") or {}
                    cur = dict(pr[name])
                    for k, v in vals.items():
                        if k not in keys:
                            raise ValueError(f"{k} can't be part of a preset.")
                        cur[k] = S.check_value(k, v)
                    pr[name] = cur
                    safeio.write_json(PRESETS_FILE, pr)
                    return f"✓ Preset '{name}' saved. Tap Load to use it."
                else:
                    raise ValueError("Unknown action.")
                safeio.write_json(PRESETS_FILE, pr)
                return f"✓ Preset '{name}' {b.get('action')}d."
            if p == "/api/copy":
                cfg = copytrade.load()
                addr = str(b["address"])
                if b.get("enabled"):
                    if str(b.get("confirm", "")).upper() != CONFIRM_WORD:
                        raise ValueError(f"Type {CONFIRM_WORD} to confirm copying.")
                    alloc = float(b.get("allocation_pct", 10))
                    if not 1 <= alloc <= 50:
                        raise ValueError("Allocation must be 1-50% of your max money.")
                    cfg[addr] = {"enabled": True, "allocation_pct": alloc, "name": b.get("name", "")}
                    msg = "Copying on. Their NEXT trades will be mirrored (when live trading is on)."
                else:
                    cfg.pop(addr, None)
                    msg = "Stopped copying. Open copied trades keep their stop losses."
                copytrade.save(cfg)
                return msg
            if p == "/api/goals":
                st = A.load_store()
                if b.get("action") == "add":
                    g = b["goal"]
                    if g.get("type") not in A.GOAL_TYPES:
                        raise ValueError("Unknown goal type.")
                    st.setdefault("goals", []).append({"name": str(g.get("name") or "My goal")[:40],
                                                       "type": g["type"], "target": float(g["target"]),
                                                       "category": "real" if g.get("category") == "real" else "paper"})
                elif b.get("action") == "delete":
                    st["goals"] = [x for i, x in enumerate(st.get("goals", [])) if i != int(b["index"])]
                A.save_store(st)
                app.refresh_achievements()
                return "Goals updated."
            if p == "/api/coins":
                return app.change_coins(b)
            if p == "/api/paper_reset":
                from .paper import PaperAccount
                app.paper = PaperAccount("default", offline=app.offline, reset=True)
                app.tick(force=True)
                return "✓ New simulated account started with your current settings."
            if p == "/api/research":
                if app.research_state == "running":
                    return "Already running."
                def run():
                    app.research_state = "running"
                    try:
                        from .__main__ import main
                        main(["research", "--basket", "--no-open"])
                        app.research_state = "done"
                        app.notify("Tests finished. Open the Results panel to see the report.")
                    except Exception as exc:
                        app.research_state = f"failed: {exc}"
                threading.Thread(target=run, daemon=True).start()
                return "Running all tests in the background (10-30 minutes the first time)."
            raise ValueError("Unknown action.")
    return H


def _quiet(fn, *a):
    try:
        fn(*a)
    except Exception as exc:  # noqa: BLE001
        print(f"(phone access: {exc})")


def _port_free(port) -> bool:
    try:
        probe = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
        probe.server_close()
        return True
    except OSError:
        return False


def _listening_pid(port) -> int | None:
    """Find which process listens on the dashboard port (macOS/Linux: lsof, Windows: netstat)."""
    try:
        if sys.platform.startswith("win"):
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3].upper() == "LISTENING":
                    return int(parts[4])
        else:
            out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                                 capture_output=True, text=True, timeout=10).stdout.split()
            return int(out[0]) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _get(url, timeout=3):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
    with opener.open(url, timeout=timeout) as r:
        return r.status, r.read()


def replace_old_server(port=PORT) -> bool:
    """If an OLDER copy of the bot (or one from another folder) holds the port, stop it.

    Returns True when the port is free afterwards, so this copy can start.
    Never touches anything that isn't the trading bot's own dashboard."""
    base = f"http://127.0.0.1:{port}"
    info = None
    try:
        code, body = _get(base + "/api/hello")
        if code == 200:
            info = json.loads(body)
    except Exception:  # noqa: BLE001  (old versions answer 404 here)
        pass
    if info is None:
        try:
            _, body = _get(base + "/")
            if b"Trading Bot" not in body and b"trading bot" not in body.lower():
                return False  # some other program: leave it alone
        except Exception:  # noqa: BLE001
            return False
    elif info.get("app") != "trading-bot":
        return False
    elif info.get("version") == __version__ and info.get("folder") == str(ROOT):
        return False  # this same copy is already running: just open it
    pid = (info or {}).get("pid") or _listening_pid(port)
    if not pid or pid == os.getpid():
        print("An older copy of the bot is still running. Close its window, then start again.")
        return False
    old = f"version {info['version']}" if info and info.get("version") else "an older version"
    print(f"Found {old} of the bot still running. Closing it and starting version {__version__}...")
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        print("Couldn't close the old copy. Close its window, then start again.")
        return False
    for _ in range(40):
        time.sleep(0.25)
        if _port_free(port):
            return True
    print("The old copy didn't close. Close its window, then start again.")
    return False


SEEN_FILE = ROOT / "logs" / ".dashboard_seen"


def _seen_client():
    """Remember that a dashboard tab is open (checked when the bot restarts)."""
    now = time.time()
    if now - getattr(_seen_client, "last", 0) < 15:
        return
    _seen_client.last = now
    try:
        SEEN_FILE.parent.mkdir(exist_ok=True)
        SEEN_FILE.write_text(str(now))
    except OSError:
        pass


def tab_already_open(window: float = 120) -> bool:
    """A dashboard tab talked to the bot in the last couple of minutes: it reconnects by itself,
    so don't open another one."""
    try:
        return time.time() - float(SEEN_FILE.read_text().strip()) < window
    except (OSError, ValueError):
        return False


def serve(offline=False, open_browser=True, port=PORT):
    # Restarts (updates, replacing an older copy) must not pop up new tabs: the open page reconnects.
    if os.environ.get("TRADINGBOT_RESTARTED") or tab_already_open():
        open_browser = False
    url = f"http://127.0.0.1:{port}/"
    try:
        probe = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
        probe.server_close()
    except OSError:
        if not replace_old_server(port):
            if SH.hello(port, timeout=8):
                print(f"The bot is already running (version {__version__}). Opening the dashboard: {url}")
                if open_browser:
                    webbrowser.open(url)
                return
            pid = SH.port_owner(port)
            if pid and pid != os.getpid() and SH.is_bot_process(pid) and SH.stop_pid(pid):
                SH.log("An old copy of the bot was frozen and holding the dashboard. Stopped it and started fresh.")
            if not _port_free(port):
                alt = next((p for p in range(port + 1, port + 11) if _port_free(p)), None)
                if alt is None:
                    print(f"Port {port} is busy and no spare port was found. Close other programs and start again.")
                    return
                SH.log(f"Port {port} is used by another program, so the dashboard opens on port {alt} for now.",
                       ok=False)
                port, url = alt, f"http://127.0.0.1:{alt}/"
    prev = SH.mark_start(ROOT, version=__version__)
    if prev and not (os.environ.get("TRADINGBOT_SUPERVISED") and os.environ.get("TRADINGBOT_RESTARTED")):
        SH.log(f"The bot stopped unexpectedly last time (started {prev.get('started', '?')}). It's running again; "
               "real-money trading waits for its health check before any new trade.")
    import atexit
    atexit.register(SH.mark_clean, ROOT)

    def _bye(*_):
        SH.mark_clean(ROOT)
        os._exit(0)
    try:
        signal.signal(signal.SIGTERM, _bye)
    except (ValueError, OSError):
        pass
    supervised = os.environ.get("TRADINGBOT_SUPERVISED") == "1"
    def _update_checks():
        time.sleep(20)
        last_check = 0.0
        while True:
            if time.time() - last_check > 3 * 3600:
                _quiet(U.check, True)
                last_check = time.time()
            try:
                new = U.auto_tick()
            except Exception as exc:  # noqa: BLE001
                new = None
                app.notify(f"✕ Auto-update didn't work: {U.friendly_error(str(exc))[:150]} The bot keeps running on the current version.")
                last_check = 0.0
                time.sleep(3 * 3600)
            if new:
                lab = U.status().get("latest_label") or f"build {new}"
                app.notify(f"✓ Auto-update: installed {lab}. Restarting the bot (about 10 seconds). "
                           "If the new version has a problem, the old one comes back by itself.")
                time.sleep(3)
                U.restart()
            time.sleep(15 * 60)
    threading.Thread(target=_update_checks, daemon=True).start()
    if R.enabled():
        threading.Thread(target=lambda: _quiet(R.start_serve, port), daemon=True).start()
    app = App(offline=offline)
    token = pysecrets.token_urlsafe(16)
    from . import keepawake as KA
    st = KA.start(bool(S.load().get("keep_awake", True)), bool(S.load().get("keep_screen")))
    if st["active"]:
        print(f"Keeping this computer awake while the bot runs ({st['method']}).")
    threading.Thread(target=KA.ping_loop, args=(lambda: S.load().get("watchdog_url", ""),), daemon=True).start()
    threading.Thread(target=app.loop, daemon=True).start()
    threading.Thread(target=app.maintenance, args=(port,), daemon=True).start()
    exit_fn = os._exit if supervised else (lambda code: SH.log(
        "The bot's main loop froze. Turn on the Watchdog (Health check) so it restarts by itself.", ok=False))
    threading.Thread(target=SH.hang_guard, args=(app.hb,), kwargs={"exit_fn": exit_fn, "root": ROOT},
                     daemon=True).start()

    def _confirm_update(limit=600):
        if not SH.pending_update(ROOT):
            return
        end = time.time() + limit
        while time.time() < end:
            time.sleep(5)
            if app.hb.count >= 1 and SH.hello(port, 10):
                SH.confirm_update(ROOT)
                return
        SH.log("The new version didn't pass its health check within 10 minutes.", ok=False)
        if supervised:  # the supervisor puts the previous version back after a second try
            SH.mark_clean(ROOT)
            os._exit(SH.UNCONFIRMED_CODE)
    threading.Thread(target=_confirm_update, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, token))
    print(f"\nDashboard: {url}\nLeave this window open while the bot runs. Close it to stop the bot.\n")
    if open_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")

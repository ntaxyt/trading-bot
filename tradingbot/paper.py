"""Paper trading: the bot trades with pretend money on live prices.

It uses exactly the same simulator as the backtests, so paper results and
test results are directly comparable. Nothing is sent to any exchange.

Your settings (settings.toml) are read every few minutes. Changes to mode,
daily loss limit, profit target, risk per trade, kill switch and pause take
effect from the next candle. Changing coins, max_money or basket needs a
fresh paper account (use --reset).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import safeio
from .push import Fanout
from . import settings as S
from .engine import EV_DAILY, EV_KILL, EV_LIQ, EV_STOP, EV_TARGET, simulate
from .live import current_market, describe_now, ensemble_signal
from .risk import account_summary, open_trade_risk
from .telegram import HELP, Telegram, parse_command

PAPER_DIR = Path(__file__).resolve().parent.parent / "paper"
LIVE_KEYS = ["mode", "daily_max_loss", "profit_target", "risk_per_trade", "kill_switch", "paused"]
FIXED_KEYS = ["coins", "max_money", "basket", "basket_share"]


class PaperAccount:
    def __init__(self, name="default", exchange="binance", offline=False, reset=False):
        PAPER_DIR.mkdir(exist_ok=True)
        self.path = PAPER_DIR / f"{name}.json"
        self.name, self.exchange, self.offline = name, exchange, offline
        s = S.load()
        loaded = None if reset else safeio.read_json(self.path, None)
        if loaded is not None:
            self.st = loaded
            print(f"Continuing simulated account '{name}' started {self.st['start'][:16]} UTC.")
        else:
            now = pd.Timestamp.now(tz="UTC").floor("4h")
            self.st = {"start": now.isoformat(), "fixed": {k: s[k] for k in FIXED_KEYS},
                       "history": [[now.isoformat(), {k: s[k] for k in LIVE_KEYS}]],
                       "tg_offset": 0, "last_events": {}}
            self.save()
            print(f"New simulated account '{name}': {s['max_money']:,.0f} USDT, mode '{s['mode']}', "
                  f"coins {', '.join(s['coins'])}.")
        self.tg = Fanout(Telegram(s["telegram_token"], s["telegram_chat_id"]))  # Telegram + phone notifications
        self.last_report = ""
        self.status = {}
        self._last_signals, self._frames = {}, {}

    def save(self):
        safeio.write_json(self.path, self.st)

    # ------------------------------------------------------------ settings
    def sync_settings(self) -> bool:
        """Record live-changeable settings changes. Returns True if changed."""
        s = S.load()
        self.tg = Fanout(Telegram(s["telegram_token"], s["telegram_chat_id"]))  # Telegram + phone notifications
        cur = {k: s[k] for k in LIVE_KEYS}
        cur["tuned"] = S.tuned_for(s)
        c = S.custom_for(s["mode"])
        if c:  # only recorded when set, so older history stays identical
            cur["custom"] = c
        if cur != self.st["history"][-1][1]:
            t = pd.Timestamp.now(tz="UTC").floor("4h") + pd.Timedelta(hours=4)
            self.st["history"].append([t.isoformat(), cur])
            self.save()
            return True
        fixed_now = {k: s[k] for k in FIXED_KEYS}
        if fixed_now != self.st["fixed"] and not getattr(self, "_warned", False):
            print("Note: coins / max_money / basket changed in settings. Those apply to a NEW paper "
                  "account: run  python -m tradingbot paper --reset")
            self._warned = True
        return False

    def schedule(self):
        hist = [(pd.Timestamp(t), S.profile_from({**S.load(), **v, "tuned": v.get("tuned"), "custom": v.get("custom")}))
                for t, v in self.st["history"]]
        paused = [(pd.Timestamp(t), v["paused"]) for t, v in self.st["history"]]
        return hist, paused

    # ------------------------------------------------------------ main update
    def update(self) -> str:
        fixed = self.st["fixed"]
        start = pd.Timestamp(self.st["start"])
        hist, paused = self.schedule()
        base_prof = hist[0][1]
        cur_prof = hist[-1][1]
        sched = hist[1:]
        coins = fixed["coins"]
        money = float(fixed["max_money"])
        basket_money = money * fixed["basket_share"] / 100 if fixed["basket"] else 0.0
        per_coin = (money - basket_money) / len(coins)
        out, equities, trades, alerts = [], {}, [], []
        self._last_signals, self._frames = {}, {}
        skipped, sources, book = [], {}, []
        prep = {}
        for coin in coins:
            sym = coin.upper() + "USDT"
            try:
                df = current_market(sym, self.exchange, self.offline)
            except Exception as exc:  # one coin failing must not stop the others
                skipped.append(f"{coin} ({str(exc)[:80]})")
                continue
            st_ = start
            if self.offline and start > df.index[-1]:
                st_ = df.index[-1] - pd.Timedelta(days=30)  # demo: replay last month
            # Just started: no candle has closed since the start yet, so the
            # account begins at the latest candle with its starting money.
            st_ = min(st_, df.index[-1])
            sig, parts = ensemble_signal(df, cur_prof, st_)
            self._last_signals[coin] = float(sig.iloc[-1])
            self._frames[coin] = df
            sources[coin] = df.attrs.get("source", "")
            sig = sig.where(df.index >= st_, 0.0)
            # Weak-signal filter from the auto-tuner, exactly as it was set at each moment.
            ms = pd.Series({pd.Timestamp(t): float((v.get("tuned") or {}).get("min_signal", 0.0))
                            for t, v in self.st["history"]}).sort_index()
            if (ms > 0).any():
                floor = ms.reindex(df.index.union(ms.index)).ffill().reindex(df.index).fillna(0.0)
                sig = sig.where(sig.abs() >= floor, 0.0)
            sig = _apply_pauses(sig, paused)
            prep[coin] = (sym, df, st_, sig, parts)
        weight = per_coin / money if money > 0 else 1.0 / len(coins)
        guarded, ov, feats, lim = self._guard(prep, cur_prof, weight, hist)
        for coin, (sym, df, st_, sig, parts) in prep.items():
            res = simulate(df, guarded.get(coin, sig), base_prof, schedule=sched)
            live = res.equity.index >= st_
            eq = res.equity[live] / res.equity[live].iloc[0] * per_coin
            equities[coin] = eq
            out.append(describe_now(sym, df, cur_prof, sig, parts))
            if res.exposure.iloc[-1] == 0 and sig.iloc[-1] != 0:
                out.append("  (No position right now: a stop loss, the risk guard or a safety limit closed or "
                           "blocked the trade. The bot re-enters when the team signals a fresh trade.)")
            trades.append((coin, df, res, eq.iloc[-1]))
            try:
                from .trades import from_sim
                book += from_sim(coin, df, res, eq, st_)
            except Exception as exc:  # noqa: BLE001  (the trade list must never break trading)
                print(f"(trade list {coin}: {exc})")
            alerts += self._new_events(coin, res, live)
        if not equities:
            raise RuntimeError(skipped[0].split(" (", 1)[1].rstrip(")") if skipped else "no coins")
        cash = per_coin * len(skipped)  # money for coins without prices stays as cash
        total = sum(e.iloc[-1] for e in equities.values()) + basket_money + cash
        risks = [open_trade_risk(c, df, r, m, total, cur_prof) for c, df, r, m in trades]
        if basket_money:
            out.append(f"Basket (memecoins/small coins): {basket_money:,.0f} USDT reserved. "
                       "Run  python -m tradingbot basket  to see its signals (experimental).")
            equities["basket_cash"] = pd.Series(basket_money, index=next(iter(equities.values())).index)
        if cash:
            out.append(f"No prices yet for: {', '.join(skipped)}. Their {cash:,.0f} USDT stays as cash.")
            equities["cash"] = pd.Series(cash, index=next(iter(equities.values())).index)
        guard = self._guard_verdicts(prep, trades, equities, cur_prof, len(coins), ov, feats, lim, risks)
        out.append("")
        out.append("TRADE RISK")
        out += [r.text() + (f"\n      Risk guard: {guard['coins'][r.coin]['summary']}" if r.coin in guard.get("coins", {}) else "")
                for r in risks]
        if guard.get("book"):
            out.append(f"  Whole account: {guard['book']['summary']}")
        out.append("")
        out.append(account_summary(equities, risks, cur_prof, money))
        if paused[-1][1]:
            out.append("\n  >>> BOT IS PAUSED. All trades closed. Resume with: python -m tradingbot resume")
        report = "\n".join(out)
        self.trade_book = book
        limit_days = sorted({t.strftime("%Y-%m-%d") for _, _, r, _ in trades
                             for t in r.events[(r.events.index >= start) & ((r.events.values & EV_DAILY) > 0)].index})
        from .risk import account_numbers
        self.status = {"balance": total, "start_money": money, "mode": cur_prof.name,
                       "paused": bool(paused[-1][1]), "limit_days": limit_days,
                       "positions": [{**r.__dict__, "guard": guard.get("coins", {}).get(r.coin)}
                                     for r in risks if r.side != "none"],
                       "guard": guard,
                       "account": account_numbers(equities, risks, cur_prof, money),
                       "updated": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
                       "signals": {c: float(v) for c, v in self._last_signals.items()},
                       "skipped": skipped, "sources": sources,
                       "last_candle": max(df.index[-1] for df in self._frames.values()).isoformat()}
        log = PAPER_DIR / f"{self.name}_log.csv"
        pd.DataFrame([{"time": pd.Timestamp.now(tz="UTC").isoformat(), "balance": round(total, 2)}]).to_csv(
            log, mode="a", header=not log.exists(), index=False)
        self.save()
        for a in alerts:
            self.tg.send(a)
        self.last_report = report
        return report

    # ------------------------------------------------------------ risk guard
    def _guard(self, prep, prof, weight, hist=()):
        """The risk guard's size multipliers, applied from the day the guard was
        switched on (older paper history stays exactly as it was traded). Each
        stretch of time uses the profile that was in force then, so changing the
        profile never rewrites what the paper account already did."""
        from . import riskguard as G, riskport as P
        lim = G.limits_for(prof.name)
        since = pd.Timestamp(self.st.setdefault("guard_since", pd.Timestamp.now(tz="UTC").floor("4h").isoformat()))
        if not prep:
            return {}, None, None, lim
        try:
            frames = {c: p[1] for c, p in prep.items()}
            sigs = {c: p[3] for c, p in prep.items()}
            feats = P.features(frames, prof)
            ov = P.overlay(frames, sigs, prof, lim, feats, weight=weight)
            segs = sorted(hist, key=lambda x: x[0]) or [(since, prof)]
            mult = ov.mult.copy()
            cache = {prof: ov.mult}
            for n, (t, pr) in enumerate(segs):
                end = segs[n + 1][0] if n + 1 < len(segs) else None
                if pr not in cache:
                    cache[pr] = P.overlay(frames, sigs, pr, G.limits_for(pr.name), P.features(frames, pr),
                                          weight=weight).mult
                m = (mult.index >= pd.Timestamp(t)) & ((mult.index < pd.Timestamp(end)) if end is not None else True)
                mult.loc[m] = cache[pr].loc[m].values
            out = {}
            for c, (_, df, _, sig, _) in prep.items():
                m = mult[c].reindex(df.index).fillna(1.0)
                out[c] = sig * m.where(df.index >= since, 1.0)
            return out, ov, feats, lim
        except Exception as exc:  # noqa: BLE001  (the guard can only shrink trades; on a bug, trade as before)
            print(f"(risk guard skipped this update: {exc})")
            return {}, None, None, lim

    def _guard_verdicts(self, prep, trades, equities, prof, n_coins, ov, feats, lim, risks=()) -> dict:
        from . import riskguard as G, riskport as P
        if ov is None:
            return {}
        try:
            total = pd.concat(equities, axis=1).ffill().sum(axis=1)
            week = total[total.index < total.index[-1].floor("1D") - pd.Timedelta(days=total.index[-1].weekday())]
            rs = []
            for coin, df, res, _ in trades:
                j = feats.coins.index(coin)
                rs += list(P.closed_trades(res, pd.Series(feats.sd[:, j], index=feats.index))["r"])
            book = G.Book(float(total.iloc[-1]), float(total.cummax().iloc[-1]),
                          float(week.iloc[-1]) if len(week) else float(total.iloc[0]),
                          kill_switch_dd=prof.kill_switch_dd, stats=G.trade_stats(rs[-lim.kelly_window:]))
            tot = float(total.iloc[-1])
            held = {r.coin: (r.at_risk / tot, r.leverage) for r in risks if r.side != "none"} if tot > 0 else {}
            v = P.verdicts_now({c: p[1] for c, p in prep.items()}, {c: p[3] for c, p in prep.items()}, prof, lim,
                               n_coins, book, feats, ov, held, weight=(1.0 / n_coins) * (1 - (self.st["fixed"]["basket_share"] / 100 if self.st["fixed"]["basket"] else 0.0)))
            out = {"coins": {c: x.to_dict() for c, x in v["coins"].items()}, "book": v["book"].to_dict(),
                   "limits": lim.describe(), "since": self.st.get("guard_since")}
            self._log_guard(feats.index[-1], v["coins"])
            return out
        except Exception as exc:  # noqa: BLE001
            print(f"(risk guard verdicts skipped: {exc})")
            return {}

    def _log_guard(self, candle, verdicts):
        """One line per shrunk or blocked trade per candle: paper/<name>_guard.csv."""
        if self.st.get("guard_logged") == candle.isoformat():
            return
        rows = [{"candle_utc": candle.isoformat(), "coin": c, "action": v.action, "size": round(v.scale, 3),
                 "score": v.score, "reason": next((t for ok, t in v.reasons if not ok), "")}
                for c, v in verdicts.items() if v.action != "allow"]
        if rows:
            f = PAPER_DIR / f"{self.name}_guard.csv"
            pd.DataFrame(rows).to_csv(f, mode="a", header=not f.exists(), index=False)
        self.st["guard_logged"] = candle.isoformat()

    def _new_events(self, coin, res, live):
        """Alerts for things that happened since the last update."""
        names = {EV_STOP: "stop loss hit", EV_LIQ: "LIQUIDATED", EV_DAILY: "daily loss limit reached, done for today",
                 EV_TARGET: "daily profit target reached, locked in for today",
                 EV_KILL: "KILL SWITCH tripped, bot stopped for this coin"}
        last = self.st["last_events"].get(coin)
        ev = res.events[live]
        expo = res.exposure[live]
        msgs = []
        if last is not None:
            new = ev[ev.index > pd.Timestamp(last)]
            for t, code in new.items():
                for k, txt in names.items():
                    if code & k:
                        msgs.append(f"{coin}: {txt} ({t:%m-%d %H:%M} UTC)")
            old_e = expo[expo.index <= pd.Timestamp(last)]
            if len(old_e) and np.sign(old_e.iloc[-1]) != np.sign(expo.iloc[-1]):
                side = "LONG" if expo.iloc[-1] > 0 else ("SHORT" if expo.iloc[-1] < 0 else "no position")
                msgs.append(f"{coin}: now {side} ({abs(expo.iloc[-1]):.2f}x)")
        self.st["last_events"][coin] = ev.index[-1].isoformat()
        return msgs

    # ------------------------------------------------------------ telegram
    def handle_telegram(self):
        if not self.tg.enabled:
            return False
        self.st["tg_offset"], msgs = self.tg.poll(self.st.get("tg_offset", 0))
        changed = False
        for chat, text in msgs:
            cmd, args = parse_command(text)
            if not self.tg.chat_id:
                self.tg.send(f"Your chat id is {chat}. On your computer run:\n"
                             f"python -m tradingbot set telegram_chat_id {chat}", chat)
                continue
            if chat != self.tg.chat_id:
                continue  # not you: ignore
            reply = self.command(cmd, args)
            changed |= cmd in ("pause", "resume", "set")
            self.tg.send(reply)
        self.save()
        return changed

    def command(self, cmd, args) -> str:
        try:
            if cmd in ("start", "help", None):
                return HELP
            if cmd == "pause":
                return S.set_value("paused", "true")
            if cmd == "resume":
                return S.set_value("paused", "false")
            if cmd == "set":
                if len(args) < 2:
                    return "Usage: /set <setting> <value>, e.g. /set daily_max_loss 3"
                if S.ALIASES.get(args[0].lower(), args[0].lower()) == "mode":
                    return S.apply_profile("_".join(args[1:]))
                return S.set_value(args[0], args[1:])
            if cmd == "settings":
                return S.explain()
            if cmd == "risk":
                return self.last_report or "No report yet, wait for the first update."
            if cmd == "status":
                rep = self.last_report
                i = rep.find("ACCOUNT RISK")
                return rep[i:i + 600] if i >= 0 else "No report yet."
        except ValueError as exc:
            return f"Not changed: {exc}"
        return "Unknown command. Send /help"


def _apply_pauses(sig: pd.Series, paused) -> pd.Series:
    """Zero the signal during paused stretches. paused = [(time, bool), ...]."""
    on = pd.Series(False, index=sig.index)
    for (t, p), nxt in zip(paused, paused[1:] + [(None, None)]):
        m = sig.index >= t
        if nxt[0] is not None:
            m &= sig.index < nxt[0]
        on[m] = bool(p)
    return sig.where(~on, 0.0)


def run(name="default", exchange="binance", once=False, offline=False, reset=False):
    acct = PaperAccount(name, exchange, offline, reset)
    last_bar = None
    while True:
        changed = acct.sync_settings() | acct.handle_telegram()
        bar = pd.Timestamp.now(tz="UTC").floor("4h")
        if bar != last_bar or changed:
            try:
                rep = acct.update()
                print("\n" + "=" * 70 + f"\n{pd.Timestamp.now(tz='UTC'):%Y-%m-%d %H:%M} UTC\n" + rep)
                last_bar = bar
            except Exception as exc:  # network hiccup: try again shortly
                print(f"Update failed ({exc}); retrying in a minute.")
                time.sleep(60)
        if once:
            return acct
        time.sleep(10)

"""V2 AI day-trader, PAPER ONLY. Practises on fake money beside the real bot.

Every closed 15-minute candle: look at the market the way the lab did, ask the model how likely
price is higher in 4 hours, and size a fake position from that. It shows what it sees and why.
It never places a real order. The lab (tradingbot/ai_lab_report.json) decides whether it ever earns that right.
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

from . import copilot, safeio
from . import intraday as I
from . import settings as S

ROOT = Path(__file__).resolve().parent.parent
LAB_FILE = Path(__file__).resolve().parent / "ai_lab_report.json"
STATE_FILE = ROOT / "paper" / "ai.json"
DATA = ROOT / "data"
BAR = pd.Timedelta(minutes=15)
HISTORY_DAYS = 420
START_MONEY = 1000.0


def lab_report(path: Path = LAB_FILE) -> dict:
    return safeio.read_json(path, {}) or {}


def verdict(report: dict) -> dict:
    """The gate: AI may only be considered for real money if it earns after fees on every coin, out of sample,
    and still earns when fees are doubled. Nothing else counts."""
    head = (report.get("headline") or {})
    if not head:
        return {"passed": False, "text": "No lab results yet. Run the lab (Settings > Tests & tools).", "checks": []}
    checks = []
    for coin, r in head.items():
        checks.append({"coin": coin, "name": "Earns after normal fees (Sharpe 1 or more)", "ok": r["taker"]["sharpe"] >= 1.0,
                       "value": f"Sharpe {r['taker']['sharpe']:.2f}, {r['taker']['per_year']:+.0%}/yr"})
        checks.append({"coin": coin, "name": "Still earns with fees doubled (Sharpe 0.5 or more)", "ok": r["taker2x"]["sharpe"] >= 0.5,
                       "value": f"Sharpe {r['taker2x']['sharpe']:.2f}"})
    ok = all(c["ok"] for c in checks)
    return {"passed": ok, "checks": checks,
            "text": ("Passed every test. It may be tried with tiny real money, only if you choose." if ok else
                     "Not ready. After real trading fees it loses money in the tests, so it stays on paper.")}


class AIPaper:
    def __init__(self, data_fn=None, state_path: Path = STATE_FILE, news_fn=None, offline=False):
        self.data_fn = data_fn or self._fetch
        self.news_fn = news_fn or copilot.snapshot
        self.path = state_path
        self.offline = offline
        self.lock = threading.Lock()
        self.models: dict = {}  # coin -> (model, trained_day, X_ref)
        self.view: dict = {}    # what the UI shows (rebuilt every step)
        self.state = "idle"
        self.error = ""
        self.last_run = 0.0
        self.st = safeio.read_json(self.path, None) or {"start": time.time(), "equity": START_MONEY, "coins": {},
                                                         "trades": [], "curve": [], "last_ts": {}}

    # ----------------------------------------------------------------- data
    @staticmethod
    def _fetch(coin: str, days: int = HISTORY_DAYS) -> pd.DataFrame:
        from .live import SOURCES, recent_candles
        sym = coin.upper() + "USDT"
        DATA.mkdir(exist_ok=True)
        cache = DATA / f"ai_{sym}_15m.csv"
        old = pd.read_csv(cache, index_col=0, parse_dates=True) if cache.exists() else None
        since = (old.index[-1] + BAR) if old is not None and len(old) else pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)
        err = None
        for src in SOURCES:
            try:
                new = recent_candles(sym, since, src, "15m")
                df = pd.concat([old, new]) if old is not None else new
                df = df[~df.index.duplicated()].sort_index()
                df = df[df.index >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)]
                df.to_csv(cache)
                return df
            except Exception as exc:  # noqa: BLE001
                err = exc
        if old is not None and len(old):
            return old
        raise RuntimeError(f"no 15-minute prices ({err})")

    # ----------------------------------------------------------------- model
    def _model_for(self, coin, df, btc):
        day = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
        cur = self.models.get(coin)
        if cur and cur[1] == day:
            return cur
        cfg = I.Config()
        X = I.features(df, btc if coin != "BTC" else None)
        h = cfg.horizon
        fwd = df["open"].shift(-1 - h) / df["open"].shift(-1) - 1
        y = (fwd > 0).astype(float).where(fwd.notna())
        ok = y.notna() & X.notna().all(axis=1)  # the last h bars have no answer yet: never used
        if ok.sum() < 5000:
            raise RuntimeError(f"{coin}: not enough history to train yet ({int(ok.sum())} rows)")
        m = I.make_model(cfg.seed).fit(X[ok], y[ok])
        self.models[coin] = (m, day, X[ok].tail(20000))
        return self.models[coin]

    # ----------------------------------------------------------------- one step
    def step(self, coins: list[str], force: bool = False):
        if not self.lock.acquire(blocking=False):
            return
        try:
            now = pd.Timestamp.now(tz="UTC")
            if not force and time.time() - self.last_run < 60:
                return
            self.last_run = time.time()
            self.state = "working"
            news = self.news_fn() if not self.offline else {"mood": "unknown", "size_mult": 1.0, "reasons": [], "headlines": []}
            frames = {}
            for c in dict.fromkeys(["BTC"] + [x.upper() for x in coins]):
                df = self.data_fn(c)
                frames[c] = df[df.index + BAR <= now]  # closed candles only
            cfg = I.Config()
            view = {"coins": {}, "news": news, "updated": time.time()}
            eq = float(self.st["equity"])
            for coin in [x.upper() for x in coins]:
                df, btc = frames[coin], frames["BTC"]
                model, day, ref = self._model_for(coin, df, btc)
                tail = df.tail(900)
                X = I.features(df, btc if coin != "BTC" else None).reindex(tail.index)
                good = X.notna().all(axis=1)
                prob = pd.Series(np.nan, index=tail.index)
                prob[good] = model.predict_proba(X[good])[:, 1]
                tgt = I.target_position(prob, tail, cfg) * float(news.get("size_mult", 1.0))
                c = self.st["coins"].setdefault(coin, {"pos": 0.0, "equity": START_MONEY / max(1, len(coins))})
                last_ts = pd.Timestamp(self.st["last_ts"].get(coin, 0), unit="s", tz="UTC") if self.st["last_ts"].get(coin) else None
                res = I.backtest(tail, tgt, cfg)
                if last_ts is None:
                    last_ts = tail.index[-1]  # a new account starts now: no fake history
                else:
                    new_r = res.returns[(res.returns.index > last_ts)]
                    if len(new_r):
                        c["equity"] *= float((1 + new_r).prod())
                new_pos = float(tgt.iloc[-1])
                if abs(new_pos - c["pos"]) > 1e-9 and tail.index[-1] > last_ts - BAR:
                    p = float(prob.iloc[-1]) if prob.iloc[-1] == prob.iloc[-1] else None
                    self.st["trades"] = (self.st["trades"] + [{
                        "time": tail.index[-1].isoformat(), "coin": coin, "from": round(c["pos"], 3), "to": round(new_pos, 3),
                        "price": float(tail["close"].iloc[-1]),
                        "why": (f"Model {p:.0%} sure price is higher in 4h" if p else "Co-pilot or hold rule") +
                               (f"; co-pilot: {news['mood']}" if news.get("mood") in ("careful", "stand_aside") else "")}])[-300:]
                    c["pos"] = new_pos
                self.st["last_ts"][coin] = int(tail.index[-1].timestamp())
                p_now = float(prob.iloc[-1]) if prob.iloc[-1] == prob.iloc[-1] else None
                why = I.explain(model, X.iloc[-1], ref) if good.iloc[-1] else []
                view["coins"][coin] = {"price": float(tail["close"].iloc[-1]), "prob_up": p_now,
                                       "lean": ("long" if (p_now or .5) >= cfg.threshold else "short" if (p_now or .5) <= 1 - cfg.threshold else "wait"),
                                       "pos": c["pos"], "equity": c["equity"], "why": why, "trained": day,
                                       "candle": tail.index[-1].isoformat()}
            self.st["equity"] = sum(v["equity"] for v in self.st["coins"].values())
            self.st["curve"] = (self.st["curve"] + [[int(now.timestamp()), round(self.st["equity"], 2)]])[-2000:]
            safeio.write_json(self.path, self.st)
            self.view, self.state, self.error = view, "ok", ""
        except Exception as exc:  # noqa: BLE001
            self.state, self.error = "error", str(exc)[:200]
            traceback.print_exc()
        finally:
            self.lock.release()

    def step_async(self, coins, force=False):
        if self.lock.locked():
            return
        threading.Thread(target=self.step, args=(coins, force), daemon=True).start()

    def status(self) -> dict:
        rep = lab_report()
        start = float(self.st.get("start", time.time()))
        eq = float(self.st["equity"])
        return {"state": self.state, "error": self.error, "view": self.view, "paper_only": True,
                "equity": eq, "start_money": START_MONEY, "return": eq / START_MONEY - 1,
                "days": (time.time() - start) / 86400, "curve": self.st["curve"][-300:],
                "trades": self.st["trades"][-40:][::-1], "verdict": verdict(rep), "lab": {k: rep.get(k) for k in (
                    "generated", "period", "headline", "grid", "notes", "curves", "buy_hold")}}

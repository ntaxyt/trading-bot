"""Plain-language risk information: per trade, before a trade, and for the
whole account."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .engine import RiskProfile, SimResult, daily_vol

RESULTS = Path(__file__).resolve().parent.parent / "reports" / "results.csv"


def rating(risk_pct: float, leverage: float) -> str:
    """Simple label for one trade. risk_pct = % of the whole account lost if
    the stop is hit."""
    if risk_pct > 5 or leverage > 5:
        return "VERY HIGH"
    if risk_pct > 3 or leverage > 3:
        return "HIGH"
    if risk_pct > 1 or leverage > 1:
        return "MEDIUM"
    return "LOW"


def _liq_price(price, value, money, long, mmr):
    if value <= money:  # 1x or less on futures: practically no liquidation
        return 0.0
    q = value / price
    if long:
        return max(0.0, (value - money) / (q * (1 - mmr)))
    return (money + value) / (q * (1 + mmr))


@dataclass
class TradeRisk:
    coin: str
    side: str
    leverage: float
    value: float
    entry: float
    price: float
    stop: float
    liquidation: float
    at_risk: float
    at_risk_pct: float     # of the WHOLE account
    label: str

    def text(self, cur="USDT") -> str:
        if self.side == "none":
            return f"  {self.coin}: no open trade."
        s = (f"  {self.coin}: {self.side.upper()} {self.value:,.2f} {cur} worth ({self.leverage:.2f}x), "
             f"entry {self.entry:,.6g}, now {self.price:,.6g}\n")
        if self.stop > 0:
            d = abs(self.stop / self.price - 1)
            s += (f"      Stop loss {self.stop:,.6g} ({d:.1%} away). If hit you lose about "
                  f"{self.at_risk:,.2f} {cur} = {self.at_risk_pct:.2f}% of your account.\n")
        else:
            s += "      No stop loss on this trade.\n"
        if self.liquidation > 0:
            d = abs(self.liquidation / self.price - 1)
            s += f"      Liquidation price {self.liquidation:,.6g} ({d:.1%} away; the stop is set to trigger first).\n"
        s += f"      Risk rating: {self.label}"
        return s


def open_trade_risk(coin, df: pd.DataFrame, res: SimResult, money_now: float,
                    account_total: float, prof: RiskProfile) -> TradeRisk:
    e = float(res.exposure.iloc[-1])
    price = float(df["close"].iloc[-1])
    if e == 0 or money_now <= 0:
        return TradeRisk(coin, "none", 0, 0, 0, price, 0, 0, 0, 0, "NONE")
    value = abs(e) * money_now
    units = value / price
    stop = float(res.stop.iloc[-1]) if res.stop is not None else 0.0
    liq = float(res.liquidation.iloc[-1]) if res.liquidation is not None else 0.0
    if stop > 0:
        at_risk = units * abs(price - stop) + value * (prof.fee + prof.slippage)
    else:
        at_risk = value  # no stop: in theory the whole position
    pct = 100 * at_risk / account_total
    return TradeRisk(coin, "long" if e > 0 else "short", abs(e), value,
                     float(res.entry.iloc[-1]) if res.entry is not None else price,
                     price, stop, liq if liq > 0 else 0.0, at_risk, pct, rating(pct, abs(e)))


def preview_trade(coin, df: pd.DataFrame, prof: RiskProfile, strength: float,
                  money: float, account_total: float | None = None) -> str:
    """What a NEW trade would look like if the bot entered now."""
    account_total = account_total or money
    if strength == 0 or (strength < 0 and not prof.allow_short):
        return f"  {coin}: the bot would not open a trade now."
    price = float(df["close"].iloc[-1])
    sd = prof.stop_vol_mult * float(daily_vol(df).iloc[-1])
    frac = min(prof.risk_per_trade / sd, prof.max_leverage) * min(abs(strength), 1)
    value = frac * money
    long = strength > 0
    stop = price * (1 - sd) if long else price * (1 + sd)
    at_risk = value * sd + value * 2 * (prof.fee + prof.slippage)
    liq = _liq_price(price, value, money, long, prof.maintenance_margin) if prof.market == "futures" else 0
    pct = 100 * at_risk / account_total
    s = (f"  {coin}: would go {'LONG' if long else 'SHORT'} {value:,.2f} worth ({frac:.2f}x of {money:,.0f}), "
         f"stop at {stop:,.6g} ({sd:.1%} away).\n"
         f"      Money at risk if the stop is hit: {at_risk:,.2f} = {pct:.2f}% of the account.")
    if liq:
        s += f"\n      Liquidation price about {liq:,.6g} ({abs(liq / price - 1):.1%} away)."
    return s + f"\n      Risk rating: {rating(pct, frac)}"


def mode_history(profile_name: str) -> dict:
    """What the recommended strategy did in the tests for this mode."""
    try:
        t = pd.read_csv(RESULTS)
    except FileNotFoundError:
        return {}
    r = t[(t.profile == profile_name) & (t.strategy == "trend_ensemble")]
    if r.empty:
        return {}
    out = {"worst_drop": float(r.max_drawdown.min()), "yearly": float(r.cagr.mean())}
    if "bad_day_1in100" in r:
        out["bad_day"] = float(r.bad_day_1in100.min())
        out["worst_day"] = float(r.worst_day.min())
    return out


def account_numbers(equities: dict, trades: list, prof: RiskProfile, start_money: float) -> dict:
    total = pd.concat(equities, axis=1).ffill().sum(axis=1)
    now = float(total.iloc[-1])
    today = total.index[-1].floor("1D")
    before = total[total.index < today]
    day_start = float(before.iloc[-1]) if len(before) else float(total.iloc[0])
    pnl = now / day_start - 1
    lim = prof.daily_loss_limit
    return {"balance": now, "day_start": day_start, "today_pct": pnl,
            "daily_limit": lim, "limit_used": max(0.0, -pnl) / lim if lim > 0 else 0.0,
            "room_left": max(0.0, lim + min(pnl, 0)) * day_start,
            "target": prof.daily_profit_target,
            "in_trades": sum(t.value for t in trades),
            "at_risk": sum(t.at_risk for t in trades),
            "kill_switch": prof.kill_switch_dd, "history": mode_history(prof.name),
            "curve": [[t.isoformat(timespec="minutes"), round(float(v), 2)]
                      for t, v in total.iloc[-500:].items()]}


def account_summary(equities: dict, trades: list, prof: RiskProfile, start_money: float,
                    cur="USDT") -> str:
    """equities: coin -> money curve (pd.Series). trades: list[TradeRisk]."""
    total = pd.concat(equities, axis=1).ffill().sum(axis=1)
    now = float(total.iloc[-1])
    today = total.index[-1].floor("1D")
    before = total[total.index < today]
    day_start = float(before.iloc[-1]) if len(before) else float(total.iloc[0])
    pnl = now / day_start - 1
    exposure = sum(t.value for t in trades) / now if now > 0 else 0
    at_risk = sum(t.at_risk for t in trades)
    lim = prof.daily_loss_limit
    used = max(0.0, -pnl) / lim if lim > 0 else 0
    lines = ["ACCOUNT RISK",
             f"  Balance {now:,.2f} {cur} ({now / start_money - 1:+.2%} since start). Mode: {prof.name}.",
             f"  Money in trades: {sum(t.value for t in trades):,.2f} {cur} = {exposure:.2f}x your balance.",
             f"  If every stop loss were hit right now you would lose about {at_risk:,.2f} {cur} "
             f"({100 * at_risk / max(now, 1e-9):.2f}%).",
             f"  Today: {pnl:+.2%}. Your daily loss limit is {lim:.1%}: "
             f"{used:.0%} of it used, {max(0, lim + min(pnl, 0)) * day_start:,.2f} {cur} of room left today."]
    if prof.daily_profit_target > 0:
        lines.append(f"  Daily profit target {prof.daily_profit_target:.1%}: "
                     f"{max(pnl, 0) / prof.daily_profit_target:.0%} reached.")
    lines.append(f"  Kill switch: the bot stops if the balance falls {prof.kill_switch_dd:.0%} below its best level.")
    h = mode_history(prof.name)
    if h:
        msg = f"  In the tests this mode's worst drop was {h['worst_drop']:.0%}"
        if "bad_day" in h:
            msg += f"; about 1 day in 100 was {h['bad_day']:.1%} or worse; the single worst day was {h['worst_day']:.1%}"
        lines.append(msg + ". Expect something similar or worse at some point.")
    return "\n".join(lines)

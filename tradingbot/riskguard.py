"""Risk guard: scores every proposed trade and the whole account, the way
professional crypto desks do, and decides ALLOW / SHRINK / BLOCK before any
order is sent.

This file is plain maths with no exchange or engine code, so the paper
trader, the real-money trader and the V3 day-trading engine can all use it.

What it checks (each one a plain-English reason with a ✓ or ✕):

* Volatility: the stop sits a set number of "normal daily moves" away and the
  size is chosen so hitting it costs a fixed slice of the account. A sudden
  burst of volatility (recent moves far bigger than normal) shrinks the trade.
* Liquidation: with leverage the stop must sit well before the price where
  the exchange would close the trade by force.
* Portfolio heat: the total loss if EVERY stop were hit at once, counting that
  crypto coins move together (correlation-adjusted).
* Crypto moves together: combined exposure to "the market" (each coin's beta
  to BTC) is capped, so 10 longs on 10 coins are not treated as 10 separate bets.
* Losses: size is cut while the account is in a drawdown and restored as it
  recovers; a weekly loss cap; a cool-down after a losing streak.
* Costs: fees, slippage and funding must not eat too much of the trade's room.
* Kelly: a fraction of the Kelly bet size from the bot's own past trades is a
  CEILING only (it can shrink a trade, never grow one).
* One 0-100 risk score per trade and for the account (higher = riskier).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace

ALLOW, SHRINK, BLOCK = "allow", "shrink", "block"


@dataclass(frozen=True)
class RiskLimits:
    """The guard's settings for one risk profile. 0 switches a check off."""
    heat_cap: float = 0.0          # max loss if every stop hits (correlation-adjusted), share of account
    beta_cap: float = 0.0          # max net market (BTC-beta) exposure, x account
    liq_buffer: float = 0.5        # stop may be at most this share of the way to liquidation
    vol_spike: float = 0.0         # recent/normal volatility above this -> shrink
    dd_start: float = 0.0          # drawdown (from the best balance) where size cuts start
    dd_full: float = 0.0           # drawdown where the cut reaches dd_floor
    dd_floor: float = 0.25         # smallest size multiplier from the drawdown rule
    weekly_loss_limit: float = 0.0  # stop new risk for the rest of the week after this loss
    streak_n: int = 0              # losing trades in a row that start a cool-down
    streak_cut: float = 0.5        # size multiplier during the cool-down
    streak_days: float = 3.0       # cool-down length
    max_cost_r: float = 0.35       # costs may use at most this share of the stop distance
    kelly_fraction: float = 0.0    # ceiling = this x Kelly (0 = off)
    kelly_min_trades: int = 40     # need this many past trades before Kelly counts
    kelly_window: int = 150        # judge Kelly on the last this-many closed trades
    kelly_floor: float = 0.5       # never cut below this x size because of Kelly
    kelly_shrinks: bool = False    # False = Kelly is shown as a warning only (tests: shrinking hurt)

    def describe(self) -> dict:
        return asdict(self)


# Per profile. Chosen with the walk-forward tests in scripts/risk_experiment.py on
# two coin sets (6 coins from Dec 2020, 8 coins from Feb 2022). A rule is ON only
# where it improved return per unit of drawdown on BOTH sets, including the years
# the settings were not chosen on. Result: the 3% correlation-adjusted heat cap
# for Maximum Growth. Everything else that was tried (drawdown size cuts, weekly
# cap, losing-streak cool-down, beta cap, Kelly shrinking, volatility bursts)
# helped on one set and hurt on the other, so it stays off. The 6% heat cap,
# liquidation buffer and cost check are safety backstops: they never triggered at
# the default numbers in the tests, but they catch edited profiles (up to 20% risk
# per trade, 10x leverage) and unusual markets. Kelly is a warning, never a size driver.
LIMITS = {
    "safe": RiskLimits(heat_cap=0.06, kelly_fraction=0.5),
    "balanced": RiskLimits(heat_cap=0.06, kelly_fraction=0.5),
    "aggressive": RiskLimits(heat_cap=0.06, kelly_fraction=0.5),
    "extreme": RiskLimits(heat_cap=0.03, kelly_fraction=0.5),
}


def limits_for(key: str) -> RiskLimits:
    return LIMITS.get(key, RiskLimits())


# ---------------------------------------------------------------- building blocks
def liq_distance(leverage: float, mmr: float = 0.005) -> float:
    """How far price can move against a position at this leverage before the
    exchange liquidates it (fraction of price). No leverage = no liquidation."""
    if leverage <= 1.0:
        return math.inf
    return max(1.0 / leverage - mmr, 1e-6)


def max_leverage_for_stop(stop_dist: float, buffer: float, mmr: float = 0.005) -> float:
    """Highest leverage at which the stop sits within `buffer` of the way to
    liquidation: stop_dist <= buffer * (1/L - mmr)."""
    if buffer <= 0 or stop_dist <= 0:
        return math.inf
    return 1.0 / (stop_dist / buffer + mmr)


def cost_in_r(stop_dist: float, fee: float, slippage: float, funding_per_day: float = 0.0,
              hold_days: float = 5.0, leverage: float = 1.0) -> float:
    """Round-trip fees + slippage + expected funding, as a share of the stop
    distance (1R). Funding is paid on the position value, so it scales with price moves 1:1."""
    if stop_dist <= 0:
        return math.inf
    return (2 * (fee + slippage) + abs(funding_per_day) * hold_days) / stop_dist


def kelly(win_rate: float, payoff: float) -> float:
    """Kelly bet (share of capital put at risk) for a bet that wins `payoff` R
    with probability win_rate and loses 1R otherwise."""
    if payoff <= 0:
        return 0.0
    return win_rate - (1 - win_rate) / payoff


def trade_stats(r_multiples) -> dict:
    """Win rate, payoff (avg win / avg loss) and expectancy in R from closed trades."""
    rs = [float(x) for x in r_multiples if x == x]
    wins = [x for x in rs if x > 0]
    losses = [-x for x in rs if x <= 0]
    n = len(rs)
    if not n:
        return {"n": 0, "win_rate": 0.0, "payoff": 0.0, "expectancy": 0.0, "kelly": 0.0}
    w = len(wins) / n
    aw = sum(wins) / len(wins) if wins else 0.0
    al = sum(losses) / len(losses) if losses else 0.0
    payoff = aw / al if al > 0 else (9.0 if aw > 0 else 0.0)
    return {"n": n, "win_rate": w, "payoff": payoff, "expectancy": sum(rs) / n, "kelly": kelly(w, payoff)}


def kelly_mult(stats: dict | None, risk_per_trade: float, lim: RiskLimits) -> float:
    """Size multiplier from the fractional-Kelly ceiling (1 = no cut)."""
    if lim.kelly_fraction <= 0 or not lim.kelly_shrinks or not stats or stats.get("n", 0) < lim.kelly_min_trades or risk_per_trade <= 0:
        return 1.0
    ceiling = lim.kelly_fraction * max(stats["kelly"], 0.0)
    return float(min(1.0, max(lim.kelly_floor, ceiling / risk_per_trade)))


def drawdown_mult(dd: float, lim: RiskLimits) -> float:
    """Size multiplier from the account's drop below its best balance (dd >= 0).
    Linear from 1 at dd_start to dd_floor at dd_full, in quarter steps, so size
    comes back gradually as the account recovers."""
    if lim.dd_start <= 0 or dd <= lim.dd_start:
        return 1.0
    full = max(lim.dd_full, lim.dd_start + 1e-9)
    x = min(1.0, (dd - lim.dd_start) / (full - lim.dd_start))
    m = 1.0 - x * (1.0 - lim.dd_floor)
    return max(lim.dd_floor, math.ceil(m * 4 - 1e-9) / 4)


def vol_spike_mult(ratio: float, lim: RiskLimits) -> float:
    if lim.vol_spike <= 0 or not ratio == ratio or ratio <= lim.vol_spike:
        return 1.0
    return max(0.25, lim.vol_spike / ratio)


def correlated_heat(risks, corr) -> float:
    """sqrt(r' C r): the loss if every stop is hit, allowing for coins moving
    together. risks: signed loss-at-stop per position (share of account)."""
    n = len(risks)
    tot = 0.0
    for i in range(n):
        for j in range(n):
            c = 1.0 if i == j else corr[i][j]
            if c != c:
                c = 1.0  # unknown correlation: assume the worst
            tot += risks[i] * risks[j] * c
    return math.sqrt(max(tot, 0.0))


# ---------------------------------------------------------------- scoring
def _band(score: float) -> str:
    return "Low" if score < 25 else "Moderate" if score < 50 else "High" if score < 75 else "Very high"


@dataclass
class Verdict:
    action: str                       # allow / shrink / block
    scale: float                      # multiply the planned size by this
    score: int                        # 0-100, higher = riskier
    level: str
    reasons: list = field(default_factory=list)   # [(ok: bool, text)]
    numbers: dict = field(default_factory=dict)

    def summary(self) -> str:
        head = {ALLOW: "✓ Allowed", SHRINK: f"✓ Allowed at {self.scale:.0%} size", BLOCK: "✕ Blocked"}[self.action]
        bad = [t for ok, t in self.reasons if not ok]
        return f"{head} · risk {self.score}/100 ({self.level})" + (f" · {bad[0]}" if bad else "")

    def to_dict(self) -> dict:
        return {"action": self.action, "scale": round(float(self.scale), 3), "score": int(self.score), "level": self.level,
                "reasons": [{"ok": bool(ok), "text": str(t)} for ok, t in self.reasons], "summary": self.summary(),
                "numbers": {k: (None if v is None else float(v) if isinstance(v, (int, float)) or hasattr(v, "dtype") else v)
                            for k, v in self.numbers.items()}}


@dataclass
class Proposal:
    """One trade the bot wants to make. Shares are of the WHOLE account."""
    coin: str
    side: int                     # +1 long, -1 short
    stop_dist: float              # stop distance, share of price
    leverage: float               # position value / money behind it (the coin's share)
    risk_share: float             # account share lost if the stop is hit (before costs)
    weight: float = 1.0           # the coin's share of the account (1/N)
    fee: float = 0.001
    slippage: float = 0.0005
    funding_per_day: float = 0.0
    mmr: float = 0.005
    vol_ratio: float = float("nan")   # recent / normal volatility
    beta: float = 1.0                 # to BTC
    corr_to_book: float = float("nan")  # average correlation with open same-side trades
    futures: bool = False


@dataclass
class Book:
    """The account right now."""
    equity: float = 1.0
    peak: float = 1.0
    week_start: float = 1.0
    losing_streak: int = 0
    cooldown_left_days: float = 0.0
    kill_switch_dd: float = 0.25
    heat: float = 0.0             # correlation-adjusted loss if all stops hit, share of account
    net_beta: float = 0.0         # signed market exposure, x account
    stats: dict | None = None     # trade_stats() of recent closed trades

    @property
    def dd(self) -> float:
        return max(0.0, 1 - self.equity / self.peak) if self.peak > 0 else 0.0

    @property
    def week_pnl(self) -> float:
        return self.equity / self.week_start - 1 if self.week_start > 0 else 0.0


def account_mult(book: Book, lim: RiskLimits) -> tuple[float, list]:
    """Size multiplier from the account's state (drawdown, weekly loss, losing streak)."""
    reasons, m = [], 1.0
    dm = drawdown_mult(book.dd, lim)
    if lim.dd_start > 0:
        reasons.append((dm >= 1.0, f"Account {book.dd:.1%} below its best: "
                        + ("full size." if dm >= 1 else f"size cut to {dm:.0%} until it recovers.")))
    m = min(m, dm)
    if lim.weekly_loss_limit > 0:
        hit = book.week_pnl <= -lim.weekly_loss_limit
        reasons.append((not hit, f"This week {book.week_pnl:+.1%} (weekly loss cap -{lim.weekly_loss_limit:.0%})"
                        + (": no new risk until Monday." if hit else ".")))
        if hit:
            m = 0.0
    if lim.streak_n > 0:
        cool = book.cooldown_left_days > 0
        reasons.append((not cool, f"{book.losing_streak} losing trade{'s' * (book.losing_streak != 1)} in a row"
                        + (f": cooling down at {lim.streak_cut:.0%} size." if cool else ".")))
        if cool:
            m = min(m, lim.streak_cut)
    return m, reasons


def assess_trade(p: Proposal, book: Book, lim: RiskLimits, risk_per_trade: float | None = None) -> Verdict:
    """Score one proposed trade and decide allow / shrink / block."""
    reasons, scale = [], 1.0
    rpt = risk_per_trade if risk_per_trade is not None else (p.risk_share / p.weight if p.weight else 0.0)
    # 1. liquidation distance
    liq = liq_distance(p.leverage, p.mmr) if p.futures else math.inf
    if math.isfinite(liq):
        share = p.stop_dist / liq
        lmax = max_leverage_for_stop(p.stop_dist, lim.liq_buffer, p.mmr)
        if lim.liq_buffer > 0 and p.leverage > lmax:
            scale = min(scale, lmax / p.leverage)
            reasons.append((False, f"Stop was {share:.0%} of the way to liquidation: leverage cut to {lmax:.1f}x "
                            f"so the stop sits well before it."))
        else:
            reasons.append((True, f"Stop is {share:.0%} of the way to liquidation ({liq:.1%} away)."))
    else:
        share = 0.0
        reasons.append((True, "No liquidation risk (no leverage)."))
    # 2. volatility burst
    vm = vol_spike_mult(p.vol_ratio, lim)
    if vm < 1:
        scale = min(scale, vm)
        reasons.append((False, f"Moves are {p.vol_ratio:.1f}x bigger than normal: size cut to {vm:.0%}."))
    elif p.vol_ratio == p.vol_ratio:
        reasons.append((True, f"Volatility {p.vol_ratio:.1f}x normal."))
    # 3. costs vs room to the stop
    cr = cost_in_r(p.stop_dist, p.fee, p.slippage, p.funding_per_day, leverage=p.leverage)
    if lim.max_cost_r > 0 and cr > lim.max_cost_r:
        reasons.append((False, f"Fees and funding would eat {cr:.0%} of the room to the stop: not worth it."))
        return _verdict(BLOCK, 0.0, p, book, share, cr, reasons)
    reasons.append((True, f"Fees and funding use {cr:.0%} of the room to the stop."))
    # 4. expected value from the bot's own past trades, fees already inside
    st = book.stats
    if st and st.get("n", 0) >= lim.kelly_min_trades:
        reasons.append((st["expectancy"] > 0, f"Past {st['n']} trades: won {st['win_rate']:.0%}, wins {st['payoff']:.1f}x "
                        f"the losses, {st['expectancy']:+.2f}R per trade after costs."))
    if lim.kelly_fraction > 0 and st and st.get("n", 0) >= lim.kelly_min_trades:
        ceiling = lim.kelly_fraction * max(st["kelly"], 0.0)
        over = rpt > ceiling
        km = kelly_mult(st, rpt, lim)
        if km < 1:
            scale = min(scale, km)
        reasons.append((not over, f"Risk per trade {rpt:.1%} vs {lim.kelly_fraction:g}x Kelly {ceiling:.1%} from that record"
                        + ((f": size cut to {km:.0%}." if km < 1 else ": above it, so this is a bold bet (warning only).")
                           if over else ".")))
    # 5. account state
    am, ar = account_mult(book, lim)
    reasons += ar
    scale = min(scale, am)
    # 6. portfolio heat and market exposure, after this trade
    if lim.heat_cap > 0:
        new_heat = math.sqrt(book.heat ** 2 + (p.risk_share * scale) ** 2
                             + 2 * book.heat * p.risk_share * scale * (p.corr_to_book if p.corr_to_book == p.corr_to_book else 1.0))
        if new_heat > lim.heat_cap and p.risk_share > 0:
            room = _room(book.heat, p.risk_share * scale, p.corr_to_book, lim.heat_cap)
            scale *= room
            reasons.append((False, f"All stops together would cost {new_heat:.1%} of the account (cap {lim.heat_cap:.1%}): "
                            f"size cut to fit."))
        else:
            reasons.append((True, f"If every stop hit at once: {new_heat:.1%} of the account (cap {lim.heat_cap:.1%})."))
    if lim.beta_cap > 0:
        add = p.side * p.beta * p.leverage * p.weight * scale
        nb = book.net_beta + add
        if abs(nb) > lim.beta_cap and abs(nb) > abs(book.net_beta):
            fit = max(0.0, (lim.beta_cap - abs(book.net_beta)) / abs(add)) if add else 1.0
            scale *= min(1.0, fit)
            reasons.append((False, f"Crypto moves together: market exposure would be {abs(nb):.1f}x "
                            f"(cap {lim.beta_cap:.1f}x), size cut to fit."))
        else:
            reasons.append((True, f"Market exposure after this trade {abs(nb):.1f}x (cap {lim.beta_cap:.1f}x)."))
    if scale <= 0.05:
        return _verdict(BLOCK, 0.0, p, book, share, cr, reasons)
    return _verdict(ALLOW if scale >= 0.999 else SHRINK, min(scale, 1.0), p, book, share, cr, reasons)


def _room(h0, r, c, cap):
    """Largest x in [0,1] with sqrt(h0^2 + (x r)^2 + 2 h0 x r c) <= cap."""
    c = 1.0 if c != c else c
    if h0 >= cap:
        return 0.0
    a, b, cc = r * r, 2 * h0 * r * c, h0 * h0 - cap * cap
    disc = b * b - 4 * a * cc
    x = (-b + math.sqrt(max(disc, 0))) / (2 * a) if a > 0 else 1.0
    return max(0.0, min(1.0, x))


def trade_score(p: Proposal, book: Book, liq_share: float, cost_r: float, scale: float = 1.0) -> int:
    """0-100: money at the stop, leverage, liquidation, volatility, correlation,
    costs and how deep the account is in a drawdown. Floors keep it in step with
    the simple rating: over 1% of the account at one stop is at least Moderate,
    over 3% (or over 3x leverage) at least High, over 5% (or 5x) Very high."""
    risk_pct = p.risk_share * scale * 100
    lev = p.leverage * scale
    parts = [
        45 * min(1.0, risk_pct / 5.0),
        10 * min(1.0, max(0.0, lev - 1) / 9),
        15 * min(1.0, liq_share / 0.8),
        10 * (min(1.0, max(0.0, p.vol_ratio - 1) / 2) if p.vol_ratio == p.vol_ratio else 0.3),
        5 * (min(1.0, max(0.0, p.corr_to_book)) if p.corr_to_book == p.corr_to_book else 0.0),
        5 * min(1.0, cost_r / 0.35),
        10 * min(1.0, book.dd / max(book.kill_switch_dd, 0.05)),
    ]
    sc = sum(parts)
    if risk_pct > 5 or lev > 5:
        sc = max(sc, 75)
    elif risk_pct > 3 or lev > 3:
        sc = max(sc, 50)
    elif risk_pct > 1 or lev > 1:
        sc = max(sc, 25)
    return int(round(min(100.0, sc)))


def _verdict(action, scale, p, book, liq_share, cost_r, reasons):
    sc = trade_score(p, book, liq_share, cost_r if math.isfinite(cost_r) else 1.0, max(scale, 0.0) or 1.0)
    return Verdict(action, scale, sc, _band(sc), reasons,
                   {"risk_pct": round(p.risk_share * scale * 100, 3), "leverage": round(p.leverage * scale, 3),
                    "liq_share": round(liq_share, 3), "cost_r": round(cost_r, 3) if math.isfinite(cost_r) else None,
                    "vol_ratio": round(p.vol_ratio, 2) if p.vol_ratio == p.vol_ratio else None})


def assess_book(book: Book, lim: RiskLimits, daily_used: float = 0.0, n_open: int = 0,
                gross: float = 0.0, open_risk: float | None = None) -> Verdict:
    """0-100 score and plain reasons for the whole account. open_risk: share of
    the account lost if every OPEN stop hit from today's prices (includes giving
    back profit already made); the score uses the larger of that and the heat."""
    reasons = []
    hc = lim.heat_cap or 0.10
    reasons.append((book.heat <= hc + 1e-9, f"Trades are sized so that all stops hit at once would cost about "
                    f"{book.heat:.1%} of the account, measured from entry"
                    + (f" (cap {lim.heat_cap:.1%})." if lim.heat_cap else ".")))
    if lim.beta_cap:
        reasons.append((abs(book.net_beta) <= lim.beta_cap, f"Market exposure {abs(book.net_beta):.1f}x "
                        f"(cap {lim.beta_cap:.1f}x): crypto coins tend to fall together."))
    else:
        reasons.append((True, f"Market exposure {abs(book.net_beta):.1f}x the account."))
    reasons.append((book.dd < book.kill_switch_dd * 0.5, f"{book.dd:.1%} below the best balance "
                    f"(the bot stops at -{book.kill_switch_dd:.0%})."))
    if open_risk is not None and open_risk > book.heat + 0.005:
        reasons.append((open_risk <= 0.10, f"From today's prices, if every open stop hit you'd lose about {open_risk:.1%} "
                        "of the account: open trades in profit have further to fall back to their stops."))
    reasons.append((daily_used < 0.75, f"{daily_used:.0%} of today's loss limit used."))
    am, ar = account_mult(book, lim)
    reasons += ar
    worst = max(book.heat, open_risk or 0.0)
    parts = [35 * min(1.0, worst / 0.10), 20 * min(1.0, abs(book.net_beta) / 3.0),
             25 * min(1.0, book.dd / max(book.kill_switch_dd, 0.05)), 10 * min(1.0, daily_used),
             10 * min(1.0, book.losing_streak / 6)]
    sc = int(round(min(100.0, sum(parts))))
    action = ALLOW if am >= 1 else (BLOCK if am <= 0 else SHRINK)
    return Verdict(action, am, sc, _band(sc), reasons,
                   {"heat": round(book.heat, 4), "net_beta": round(book.net_beta, 3), "drawdown": round(book.dd, 4),
                    "week_pnl": round(book.week_pnl, 4), "losing_streak": book.losing_streak,
                    "open": n_open, "gross": round(gross, 3)})


def with_limits(lim: RiskLimits, **changes) -> RiskLimits:
    return replace(lim, **changes)

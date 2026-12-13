"""Turn research results into a beginner-friendly HTML report."""
from __future__ import annotations

import base64
import html
import io
from datetime import datetime, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from .engine import PROFILES  # noqa: E402

BOT = "#257de0"      # categorical slot 1
BENCH = "#f47230"    # categorical slot 2
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
GOOD, BAD = "#0aac23", "#dc3c3d"

NAMES = {
    "trend_ensemble": "Trend team (recommended)",
    "trend_ensemble_2x_costs": "Trend team, fees doubled (stress test)",
    "auto": "Auto-pick (bot chooses best recent strategy)",
    "sma_cross": "Moving-average crossover",
    "tsmom": "Momentum",
    "mtf_trend": "Multi-timeframe trend",
    "donchian": "Channel breakout",
    "breakout_volume": "Breakout + volume",
    "atr_trail": "ATR trailing trend",
    "trend_tstat": "Statistically confirmed trend",
    "rsi_reversion": "RSI reversal",
    "bollinger_reversion": "Bollinger reversal",
    "regime_switch": "Regime switch",
    "ml_gbm": "Machine learning (gradient boosting)",
    "buy_hold": "Buy and hold (just buy and wait)",
}
PROFILE_TEXT = {
    "safe": "Spot only, no borrowing, no short selling. Max 1x. Risks ~2% of the account per trade.",
    "balanced": "Futures, can bet on falling prices (short). Max 2x leverage. ~2% risk per trade.",
    "aggressive": "Futures, long and short. Max 5x leverage. ~5% risk per trade.",
    "extreme": "Futures, long and short. Max 10x leverage. ~10% risk per trade. Shown as a warning.",
}


def _png(fig) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _style(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=8)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def portfolio_curve(eq: pd.DataFrame, symbols, key: str) -> pd.Series | None:
    cols = [f"{s}/{key}" for s in symbols if f"{s}/{key}" in eq]
    if len(cols) != len(symbols):
        return None
    sub = eq[cols].dropna(how="any")
    sub = sub / sub.iloc[0]
    return sub.mean(axis=1)  # equal money in each coin, never rebalanced


def equity_chart(eq, symbols, strategy="trend_ensemble") -> str:
    profiles = list(PROFILES)
    fig, axes = plt.subplots(1, len(profiles), figsize=(14, 3.4), sharey=True)
    bh = portfolio_curve(eq, symbols, "buy_hold")
    for ax, p in zip(axes, profiles):
        bot = portfolio_curve(eq, symbols, f"{p}/{strategy}")
        _style(ax)
        ax.set_yscale("log")
        if bh is not None:
            ax.plot(bh.index, bh.values, color=BENCH, lw=1.6)
            ax.annotate(f"Buy & hold x{bh.iloc[-1]:.1f}", (bh.index[-1], bh.iloc[-1]),
                        color=INK2, fontsize=8, ha="right", va="bottom")
        if bot is not None:
            ax.plot(bot.index, bot.values, color=BOT, lw=2)
            ax.annotate(f"Bot x{bot.iloc[-1]:.1f}", (bot.index[-1], bot.iloc[-1]),
                        color=INK, fontsize=8, ha="right", va="top")
        ax.set_title(p.capitalize(), color=INK, fontsize=10, loc="left")
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"x{v:g}"))
    fig.suptitle("Growth of 1 unit of money (log scale): bot vs buy & hold",
                 color=INK, fontsize=11, x=0.01, y=1.06, ha="left")
    return _png(fig)


def drawdown_chart(eq, symbols, strategy="trend_ensemble") -> str:
    profiles = list(PROFILES)
    fig, axes = plt.subplots(1, len(profiles), figsize=(14, 2.6), sharey=True)
    bh = portfolio_curve(eq, symbols, "buy_hold")
    for ax, p in zip(axes, profiles):
        _style(ax)
        bot = portfolio_curve(eq, symbols, f"{p}/{strategy}")
        if bh is not None:
            d = bh / bh.cummax() - 1
            ax.plot(d.index, d.values * 100, color=BENCH, lw=1.2)
        if bot is not None:
            d = bot / bot.cummax() - 1
            ax.fill_between(d.index, d.values * 100, 0, color=BOT, alpha=0.25, lw=0)
            ax.plot(d.index, d.values * 100, color=BOT, lw=1.2)
        ax.set_title(p.capitalize(), color=INK, fontsize=10, loc="left")
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:.0f}%"))
    fig.suptitle("How far below its previous peak the account was (drawdown). Blue = bot, orange = buy & hold",
                 color=INK, fontsize=11, x=0.01, y=1.08, ha="left")
    return _png(fig)


def _pct(x):
    return "" if pd.isna(x) else f"{x * 100:+.0f}%"


def _num(x):
    return "" if pd.isna(x) else f"{x:.2f}"


def _cls(x, good=0):
    return "" if pd.isna(x) else ("good" if x > good else "bad")


def results_table(table: pd.DataFrame, profile: str) -> str:
    t = table[(table.profile == profile) | (table.strategy == "buy_hold")]
    agg = t.groupby("strategy").agg(
        sharpe=("sharpe", "mean"), cagr=("cagr", "mean"), mdd=("max_drawdown", "min"),
        coins_profitable=("cagr", lambda s: int((s > 0).sum())), coins=("cagr", "size"),
        liq=("liquidations", "sum"), kills=("kill_switches", "sum"))
    agg = agg.sort_values("sharpe", ascending=False)
    rows = []
    for name, r in agg.iterrows():
        rows.append(
            f"<tr><td>{html.escape(NAMES.get(name, name))}</td>"
            f"<td class='{_cls(r.cagr)}'>{_pct(r.cagr)}</td>"
            f"<td class='{_cls(r.sharpe, 0.5)}'>{_num(r.sharpe)}</td>"
            f"<td>{_pct(r.mdd)}</td>"
            f"<td>{int(r.coins_profitable)}/{int(r.coins)}</td>"
            f"<td>{'' if pd.isna(r.liq) else int(r.liq)}</td>"
            f"<td>{'' if pd.isna(r.kills) else int(r.kills)}</td></tr>")
    return ("<table><tr><th>Strategy</th><th>Avg yearly return</th><th>Avg Sharpe</th>"
            "<th>Worst drop</th><th>Coins profitable</th><th>Liquidations</th>"
            "<th>Kill-switch trips</th></tr>" + "".join(rows) + "</table>")


def yearly_table(eq, symbols) -> str:
    keys = ["buy_hold"] + [f"{p}/trend_ensemble" for p in PROFILES]
    data = {}
    for k in keys:
        c = portfolio_curve(eq, symbols, k)
        if c is None:
            continue
        y = c.resample("YE").last()
        y = pd.concat([pd.Series([1.0], index=[c.index[0]]), y]).pct_change().dropna()
        data["Buy & hold" if k == "buy_hold" else k.split("/")[0].capitalize()] = y
    df = pd.DataFrame(data)
    head = "<tr><th>Year</th>" + "".join(f"<th>{c}</th>" for c in df.columns) + "</tr>"
    body = "".join(
        f"<tr><td>{i.year}{' (part)' if i.year in (df.index[0].year, df.index[-1].year) else ''}</td>"
        + "".join(f"<td class='{_cls(v)}'>{_pct(v)}</td>" for v in row) + "</tr>"
        for i, row in df.iterrows())
    return "<table>" + head + body + "</table>"


CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#191919;
background:#f9f9f9;margin:0;padding:24px;line-height:1.5}
main{max-width:1180px;margin:auto;background:#fff;padding:28px 36px;border-radius:12px}
h1{font-size:26px;margin:0 0 4px} h2{font-size:19px;margin-top:34px}
.sub{color:#666} img{max-width:100%}
table{border-collapse:collapse;margin:10px 0 18px;font-size:14px}
th,td{padding:6px 12px;border-bottom:1px solid #eee;text-align:right}
th:first-child,td:first-child{text-align:left} th{color:#666;font-weight:600}
table.basket td:nth-child(2){text-align:left} td.good{color:#0a7d1c} td.bad{color:#c22e2f}
.box{background:#f3f7fd;border-left:4px solid #257de0;padding:12px 16px;border-radius:6px;margin:14px 0}
.warn{background:#fdf3f3;border-left-color:#dc3c3d}
dt{font-weight:600;margin-top:8px} dd{margin-left:0;color:#333}
"""

GLOSSARY = [
    ("Out-of-sample (walk-forward) test", "The bot picks its settings using only the past 2 years, then trades the next 3 months it has never seen. Repeated all the way to today. Every number here comes from those unseen months, like real life."),
    ("Avg yearly return", "How much the account grew per year on average (compounded)."),
    ("Sharpe ratio", "Return divided by how bumpy the ride was. Above 1 is good, around 0.5 is mediocre, below 0 loses money."),
    ("Worst drop (max drawdown)", "The biggest fall from a high point to a later low. -50% means half the account was gone at the worst moment."),
    ("Leverage", "Trading with borrowed money. 5x leverage means a 10% price move changes your account by about 50%."),
    ("Short", "A bet that the price will fall. You profit when it goes down."),
    ("Liquidation", "On futures, if losses eat your deposit, the exchange force-closes the position and you lose it."),
    ("Stop loss", "An automatic exit if the price moves against you by a set amount. Position size is chosen so a stop costs about the 'risk per trade'."),
    ("Daily loss limit", "If the account loses more than this today, the bot closes everything and waits until tomorrow."),
    ("Kill switch", "If the account falls this far below its peak, the bot stops completely. In the tests it restarts after 30 days; in real use you decide."),
    ("Funding", "A small fee paid every 8 hours between long and short futures traders. Real historical rates are included."),
]


def risk_table(table: pd.DataFrame) -> str:
    t = table[table.strategy == "trend_ensemble"]
    rows = []
    for p in PROFILES:
        r = t[t.profile == p]
        if r.empty:
            continue
        prof = PROFILES[p]
        bad = r.bad_day_1in100.min() if "bad_day_1in100" in r else np.nan
        worst = r.worst_day.min() if "worst_day" in r else np.nan
        rows.append(f"<tr><td>{p.capitalize()}</td><td>{prof.max_leverage:g}x</td>"
                    f"<td>{prof.risk_per_trade:.0%}</td><td>{prof.daily_loss_limit:.0%}</td>"
                    f"<td>{_pct(bad)}</td><td>{_pct(worst)}</td><td>{_pct(r.max_drawdown.min())}</td></tr>")
    return ("<table><tr><th>Mode</th><th>Max leverage</th><th>Risk per trade</th><th>Daily loss limit</th>"
            "<th>1 day in 100 is this bad</th><th>Worst single day</th><th>Worst drop overall</th></tr>"
            + "".join(rows) + "</table>")


def basket_section(bt: pd.DataFrame, bc: pd.DataFrame) -> str:
    fig, axes = plt.subplots(1, len(PROFILES), figsize=(14, 3.2), sharey=True)
    bh = bc["buy_hold"].dropna()
    for ax, p in zip(axes, PROFILES):
        _style(ax)
        ax.set_yscale("log")
        ax.plot(bh.index, bh.values, color=BENCH, lw=1.4)
        for key, ls in (("trend_team", "-"), ("short_term_team", "--")):
            c = bc.get(f"{p}/{key}")
            if c is not None:
                c = c.dropna()
                ax.plot(c.index, c.values, color=BOT, lw=1.8, ls=ls)
                ax.annotate(f"{'Trend' if key == 'trend_team' else 'Short-term'} x{c.iloc[-1]:.2f}",
                            (c.index[-1], c.iloc[-1]), color=INK, fontsize=8, ha="right",
                            va="bottom" if key == "trend_team" else "top")
        ax.annotate(f"Buy & hold x{bh.iloc[-1]:.2f}", (bh.index[-1], bh.iloc[-1]), color=INK2,
                    fontsize=8, ha="right", va="top")
        ax.set_title(p.capitalize(), color=INK, fontsize=10, loc="left")
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"x{v:g}"))
    fig.suptitle("Memecoin / small-coin basket: growth of 1 unit (log). Solid = trend team, dashed = short-term team, orange = buy & hold",
                 color=INK, fontsize=11, x=0.01, y=1.06, ha="left")
    img = _png(fig)
    rows = []
    for p in PROFILES:
        r = bt[bt.profile == p].set_index("strategy")
        for name in ("trend_team", "short_term_team", "pump_rider", "fast_breakout", "xs_momentum", "breakout_volume"):
            if name not in r.index:
                continue
            x = r.loc[name]
            harsh = r.loc[name + "_2x_costs"].cagr if name + "_2x_costs" in r.index else np.nan
            rows.append(f"<tr><td>{p.capitalize()}</td><td>{html.escape(BASKET_NAMES.get(name, name))}</td>"
                        f"<td class='{_cls(x.cagr)}'>{_pct(x.cagr)}</td><td class='{_cls(x.sharpe, 0.5)}'>{_num(x.sharpe)}</td>"
                        f"<td>{_pct(x.max_drawdown)}</td><td class='{_cls(harsh)}'>{_pct(harsh)}</td></tr>")
    b = bt[bt.strategy == "buy_hold"].iloc[0]
    return f"""<h2>Memecoins and small coins (separate, experimental)</h2>
<p class='sub'>34 coins, including ones that collapsed or were delisted (LUNA, FTT, WAVES, SRM, ANC, XEM, EOS, MATIC).
A coin only counts when it had been listed 60+ days and traded over $10M a day. Slippage 0.3% per trade,
max 20% of the basket in one coin, leverage capped at 3x. Settings re-chosen every 3 months on the past year.</p>
<div class='box warn'>Buying and holding the whole basket: {_pct(b.cagr)} a year with a worst drop of {_pct(b.max_drawdown)}.
The bot's strategies made small, steady-looking profits, but most turned into losses when fees were doubled,
and gains shrank in 2025-2026. Experimental only.</div>
<img src='{img}'>
<table class='basket'><tr><th>Mode</th><th>Strategy</th><th>Per year</th><th>Sharpe</th><th>Worst drop</th><th>Per year, fees doubled</th></tr>
{''.join(rows)}</table>"""


BASKET_NAMES = {"trend_team": "Trend team", "short_term_team": "Short-term team",
                "pump_rider": "Pump/dump rider", "fast_breakout": "Fast volume breakout",
                "xs_momentum": "Coin-ranking momentum", "breakout_volume": "Breakout + volume"}


def build_report(table: pd.DataFrame, eq: pd.DataFrame, out: Path,
                 symbols=("BTCUSDT", "ETHUSDT"), market_now: str = "", basket=None) -> Path:
    t = table
    ens = t[t.strategy == "trend_ensemble"]
    profiles_html = "".join(
        f"<h3>{p.capitalize()}</h3><p class='sub'>{PROFILE_TEXT[p]}</p>{results_table(t, p)}"
        for p in PROFILES)
    bh = t[t.strategy == "buy_hold"]
    best_safe = ens[ens.profile == "safe"]
    summary = f"""
<div class='box'><b>Short version.</b> Across {len(bh)} coins, the strategies that made money on data they had
never seen were the <b>trend-following and breakout</b> ones. Mean-reversion ("buy the dip"),
regime switching and the machine-learning model did <b>not</b> hold up, so the bot does not use them by default.
In safe mode the recommended "trend team" averaged {_pct(best_safe.cagr.mean())} a year with a worst drop of
{_pct(best_safe.max_drawdown.min())}, while simply buying and holding made more ({_pct(bh.cagr.mean())} a year) but
fell as much as {_pct(bh.max_drawdown.min())} along the way.</div>
<div class='box warn'><b>Important.</b> These tests cover a period when crypto went up a lot. Past results do not
guarantee future ones. More leverage means much deeper crashes: the aggressive profile's worst drop was
{_pct(ens[ens.profile == "aggressive"].max_drawdown.min())} and the extreme profile's was
{_pct(ens[ens.profile == "extreme"].max_drawdown.min())}, and extreme made less than aggressive on
{int((ens[ens.profile == "extreme"].set_index("symbol").cagr < ens[ens.profile == "aggressive"].set_index("symbol").cagr).sum())}
of {len(bh)} coins. Start with paper trading, then small amounts.</div>"""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    doc = f"""<!DOCTYPE html><html><head><meta charset='utf-8'><title>Trading bot research report</title>
<style>{CSS}</style></head><body><main>
<h1>Trading bot research report</h1>
<p class='sub'>Generated {now}. All results are out-of-sample, after fees, slippage and futures funding.</p>
{summary}
{market_now}
<h2>Recommended strategy, every risk level</h2>
<p class='sub'>Money split equally between {' and '.join(s.replace('USDT', '') for s in symbols)}.</p>
<img src='{equity_chart(eq, symbols)}'>
<img src='{drawdown_chart(eq, symbols)}'>
<h2>Year by year (trend team, {' + '.join(s.replace('USDT', '') for s in symbols)})</h2>
{yearly_table(eq, symbols)}
<h2>How much risk each mode takes</h2>
<p class='sub'>Recommended strategy, worst case across the coins tested.</p>
{risk_table(t)}
<h2>Every strategy, every risk level</h2>
<p class='sub'>Averaged over {', '.join(sorted(bh.symbol))}. Green = made money / Sharpe above 0.5.</p>
{profiles_html}
{basket_section(*basket) if basket is not None else ''}
<h2>Words used in this report</h2><dl>{''.join(f'<dt>{a}</dt><dd>{b}</dd>' for a, b in GLOSSARY)}</dl>
</main></body></html>"""
    out.write_text(doc, encoding="utf-8")
    return out

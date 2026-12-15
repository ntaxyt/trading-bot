# Results (plain English)

## Risk guard (Dec 2026): what professional risk rules did, tested honestly

Every trade now passes a risk check before any order (simulated or real): stop distance in
volatility units, distance to liquidation, fees + funding vs. the stop, correlation-adjusted
"heat" (the loss if every stop hit at once, allowing for coins moving together), market
(BTC-beta) exposure, drawdown size cuts, a weekly loss cap, a losing-streak cool-down and a
fractional-Kelly check. Each trade and the whole account get a 0-100 risk score with reasons.

How it was tested: the bot's real trend-team signals, walk-forward (every trade out of sample),
account split evenly between coins, fees, slippage and funding included. Two coin sets:
**main** = BTC ETH BNB XRP ADA LTC, Dec 2020 - Nov 2026; **wider** = the same + LINK, DOGE,
Feb 2022 - Nov 2026. Settings were picked on the years up to Dec 2023 and a rule was kept only
if it ALSO improved return per unit of drawdown afterwards AND on the other coin set.
Reproduce: `python scripts/risk_experiment.py final` (writes reports/risk_guard.json).

| Profile | Coins | Before: yearly / worst drop / return per drop | After |
|---|---|---|---|
| Conservative | main | +4.8% / -7.6% / 0.63 | same |
| Standard | main | +5.3% / -13.7% / 0.39 | same |
| Growth | main | +13.1% / -22.3% / 0.59 | same |
| **Maximum Growth** | main | +13.1% / -33.8% / 0.39 | **+12.7% / -22.3% / 0.57** |
| Conservative | wider | +3.4% / -6.3% / 0.54 | same |
| Standard | wider | +4.9% / -12.5% / 0.39 | same |
| Growth | wider | +5.0% / -23.8% / 0.21 | same |
| **Maximum Growth** | wider | +7.8% / -33.3% / 0.23 | **+8.7% / -18.1% / 0.48** |

What survived: a **3% correlation-adjusted heat cap for Maximum Growth**. Crypto coins fall
together, so 6 longs are close to one big bet; capping the combined loss-at-the-stops cut the
worst drop by about a third to a half while keeping the yearly return.

What did NOT survive (helped on one coin set, hurt on the other, so it is off): drawdown size
cuts, weekly loss cap, losing-streak cool-down, beta cap, volatility-burst shrinking, and
Kelly-based shrinking. Kelly looked great on the main set (Growth worst drop -22% -> -13%) but
cut Standard's return from +4.9% to +1.2% a year on the wider set. It stays as a warning in
the reasons, never as something that sizes trades.

Safety backstops that are on everywhere but never triggered at the default numbers: 6% heat
cap, stop at most half way to liquidation, fees + funding at most 35% of the stop distance.
They catch edited profiles (up to 20% risk per trade, 10x leverage) and unusual markets.

About "up to 90% a year": no profile came close in these tests. The best yearly result was
about +13% with a worst drop of 22-34%. Past results don't guarantee future ones.

## V2 AI day-trader lab (Dec 2026): the honest result

15-minute candles, BTC and ETH, April 2024 to November 2026, machine-learning model retrained every
30 days on past data only (labels that reach into the future are cut off). Fees and slippage included.
Every variant was written down before running (`scripts/ai_lab.py`).

| | Before fees | Cheap fees (maker) | Normal fees (taker) | Fees doubled |
|---|---|---|---|---|
| BTC Sharpe | 1.48 | -0.32 | **-4.46** | -10.07 |
| ETH Sharpe | 0.65 | -0.60 | **-3.51** | -7.54 |

**The model finds a small real pattern** (right 56-59% of the time when confident), but each trade gains a few
hundredths of a percent and round-trip fees are 0.2% (taker) or 0.06% (maker). Fees eat the edge in all 12
variants tried (only ETH with a 24-hour horizon reaches break-even; picking it afterwards would be cherry-picking).
**Verdict: the AI stays on paper.** The dashboard's AI page shows this gate and what the model sees every 15 minutes.
The trend team from V1 remains the only strategy that earned out of sample.

All numbers are **out-of-sample**: the bot chose its settings using only the
past, then traded months it had never seen. Fees, slippage and real futures
funding are included. Test periods: BTC and ETH April 2020 to November 2026,
BNB from June 2020, SOL from March 2023. Candles: 4 hours.

## v1.22 update (Dec 2026): the team got 2 new members, tested honestly

What was done: two more textbook trend rules (an ATR trailing-stop trend
follower, and a "statistically confirmed" momentum rule that bets bigger when
the trend is cleaner) joined the team (now 7 rules). The plan and the list of
variants were written down BEFORE running (see `scripts/experiment_v122.py`),
the settings of every rule are still chosen only from the past (walk-forward),
and every number below includes fees, slippage and funding. Nothing was tuned
afterwards.

Average over BTC, ETH, BNB, SOL, out of sample (old 5-rule team -> new 7-rule team):

| Mode | Sharpe | Worst drop | Per year |
|---|---|---|---|
| safe | 1.03 -> **1.13** | -13% -> **-11%** | +9.5% -> +9.8% |
| balanced | 0.71 -> **0.89** | -20% -> -19% | +9.1% -> +11.5% |
| aggressive | 0.83 -> **0.96** | -53% -> **-43%** | +31% -> +38% |

With fees and slippage doubled the new team still makes money in every mode
(Sharpe 1.01 safe, 0.77 balanced, 0.83 aggressive). Buy and hold, same period:
about +48%/yr but a **-77% worst drop**.

**"Only take the good trades" filters were tested and rejected.** Skipping
trades when the rules only weakly agree, or halving size in choppy markets,
did NOT beat simply following the team (average Sharpe fell in 7 of 9 cases;
the two exceptions, both balanced mode with an agreement filter, gained
+0.06 and +0.01, within noise). The team's vote is already a confidence measure: the bot trades bigger
when more rules agree. So the bot does not hand-pick trades; it uses what held up.

**Extreme (10x) got no better and stays "not recommended"**: -79% average worst
drop, and on BNB it lost money out of sample.

What this does and does not mean: this is the best honestly-tested setup found,
not a guarantee. The edge is modest, crypto trends can stop working, and the
period tested (2020-2026) was friendly to trend followers. No setup avoids
losing trades or drawdowns; the safe mode's job is to keep them small.

Not built, and why: funding-rate carry and cross-coin momentum need hedged
positions on several coins at once, which this account simulator cannot test
honestly yet, so they stay out until they can be validated.

## The short version

1. **Trend-following and breakout strategies worked. Nothing else did.**
   They made money on all 4 coins. "Buy the dip" (mean reversion), regime
   switching and machine learning lost money or were unreliable, so the bot
   doesn't use them by default.
2. **The recommended "trend team"** (5 trend/breakout rules voting together)
   was the only strategy profitable on **every coin at every risk level**, and
   it stayed profitable with **double** fees and slippage.
3. **Buying and holding made more money in this period**, because crypto went
   up a lot, but it **fell about 80%** at its worst. The bot's safe mode never
   fell more than ~17%.
4. **More leverage = much bigger crashes.** The aggressive profile came close
   to buy-and-hold returns with smaller drops. The extreme (10x) profile won
   big on BTC but fell 75-90% on every coin. Not recommended.

## Recommended strategy, money split 50/50 between BTC and ETH

| | $1,000 became | Per year | Sharpe | Worst drop |
|---|---|---|---|---|
| Buy and hold | $10,670 | +43% | 0.87 | **-79%** |
| Bot, safe | $1,910 | +10% | **1.24** | **-8%** |
| Bot, balanced | $1,810 | +9% | 0.81 | -18% |
| Bot, aggressive | $7,730 | +36% | 0.98 | -45% |
| Bot, extreme | $20,900 | +58% | 0.97 | -72% |

*Sharpe = return per unit of bumpiness. Above 1 is good.*

Year by year the bot was far steadier. In 2022 (crypto crash), buy-and-hold
lost 67% while the bot lost 3-4% in safe/balanced and **gained** 16% in
aggressive mode (it shorted the fall).

## Recommended strategy, each coin

| Profile | BTC | ETH | BNB | SOL |
|---|---|---|---|---|
| Buy and hold | +39%/yr, worst -77% | +46%/yr, -81% | +70%/yr, -72% | +36%/yr, -78% |
| safe | +11%/yr, -11% | +9%, -12% | +9%, -17% | +8%, -13% |
| balanced | +11%, -16% | +8%, -27% | +10%, -22% | +8%, -13% |
| aggressive | +36%, -62% | +36%, -51% | +26%, -61% | +26%, -38% |
| extreme | +73%, -75% | +21%, -85% | +5%, -90% | +25%, -79% |

No liquidations in any of these runs: the stop losses always closed trades
first. The kill switch tripped 0 times in safe/balanced, 0-2 times per coin in
aggressive and 2-6 times in extreme.

## Every strategy (average Sharpe across the 4 coins)

| Strategy | Type | safe | balanced | aggressive | extreme | Verdict |
|---|---|---|---|---|---|---|
| **Trend team** | ensemble | **1.04** | 0.71 | **0.83** | 0.71 | ✅ recommended |
| Breakout + volume | breakout | 0.92 | 0.85 | 0.74 | 0.78 | ✅ |
| Momentum | trend | 0.97 | 0.58 | 0.56 | 0.30 | ✅ |
| Multi-timeframe trend | trend | 0.91 | 0.62 | 0.60 | 0.47 | ✅ |
| Channel breakout | breakout | 0.74 | 0.52 | 0.37 | 0.39 | ✅ |
| Moving-average crossover | trend | 0.60 | 0.46 | 0.35 | 0.49 | ok |
| Auto-pick (bot switches to the recent best) | meta | 0.80 | 0.92 | 0.54 | 0.47 | ok, but noisier than the team |
| Machine learning | ML | 0.11 | -0.23 | -0.24 | -0.18 | ❌ not reliable |
| Regime switch | adaptive | -0.04 | -0.65 | -0.91 | -0.77 | ❌ |
| RSI reversal | mean reversion | -0.31 | -1.03 | -0.69 | -0.68 | ❌ |
| Bollinger reversal | mean reversion | -0.38 | -0.54 | -0.55 | -0.60 | ❌ |

## Daily profit target: tested, and it hurts

Stopping for the day once up X% (trend team):

| | No target | 1% target | 2% target | 5% target |
|---|---|---|---|---|
| BTC safe | +11%/yr | +2% | +5% | +11% |
| BTC aggressive | +36%/yr | +1% | +9% | +23% |
| ETH safe | +9%/yr | +7% | +9% | +9% |
| ETH aggressive | +36%/yr | +3% | +1% | +12% |

Trend strategies earn most of their money on a few huge days. A target cuts
exactly those days short. It's available as a setting (it never adds risk),
but the default is off.

## Memecoins and small coins (separate basket, experimental)

**Setup, built to avoid fooling ourselves:**
- 34 coins chosen by category up front (15 memecoins: DOGE, SHIB, PEPE,
  FLOKI, BONK, WIF, BOME, PEOPLE, MEME, TURBO, NEIRO, PNUT, ACT, TRUMP, 1000SATS;
  19 small/mid caps), **including coins that collapsed or were delisted**:
  LUNA, FTT, WAVES, SRM, ANC, LUNC, XEM, EOS, MATIC. A trading halt ends a
  coin's history (so LUNA's crash is a real loss, not a "new LUNA" profit).
- A coin is only tradable once listed 60+ days and averaging $10M+ a day of
  volume over the last 30 days.
- 0.3% slippage per trade (6x the big-coin assumption), max 20% of the basket
  per coin, leverage capped at 3x even in aggressive/extreme.
- Same walk-forward method, but settings re-chosen every 3 months on the past
  **year** and picked on the whole basket at once (so a coin with a lucky past
  can't get its own custom settings). Test period: 2021 to November 2026.
- New short-term strategies made for this: a **pump/dump rider** (fast move +
  heavy volume, trailing exit or time exit), a **fast volume breakout**
  (3-10 day highs/lows, out in 1-2 days), and **coin-ranking momentum** (hold
  the strongest coins of the past days, short the weakest).

**Results:**

| | Per year | Sharpe | Worst drop | Per year with fees doubled |
|---|---|---|---|---|
| Buy and hold the basket | -4% | 0.45 | **-96%** | |
| Safe, trend team | +3% | 0.72 | -9% | +2% |
| Safe, short-term team | +2% | 0.67 | -6% | +1% |
| Safe, pump/dump rider | +3% | 0.89 | -6% | |
| Balanced, trend team | +4% | 0.54 | -15% | 0% |
| Aggressive, trend team | +8% | 0.45 | -33% | -3% |
| Aggressive, short-term team | +5% | 0.36 | -35% | -9% |
| Extreme, short-term team | +2% | 0.21 | -58% | -19% |

In plain words:
- **Holding memecoins was a disaster overall** once the dead coins are counted.
  2021 was +1,285%, then -86% in 2022 and -80% in 2025.
- The bot **avoided those crashes** and made small, steady-looking profits.
  But they're thin: double the trading costs (very possible with memecoins)
  and most of them turn into losses, especially with leverage.
- **Short-term strategies did not beat the slower trend ones.** Gains also
  shrank in 2025-2026.
- Verdict: no "stable short-term profit" machine here. It's available as an
  **experimental option** (`basket = true`, default 10% of your money), not
  a main strategy.

## Honest notes

- **The machine-learning model.** A gradient-boosting model reading 20+
  market features (multi-timeframe momentum, trend distance, volatility,
  volume, RSI, funding rates...) was retrained every 3 months on past data
  only. Its first version found a small real edge before costs, but traded
  ~600 times a year and fees ate it. A calmer second version helped on BTC and
  BNB but lost on ETH and SOL. I stopped there on purpose: tweaking it until
  the numbers look good would be overfitting. It is also fragile: a tiny
  data fix (one funding value per coin) moved its results noticeably, while
  the rule-based strategies didn't change at all. The bot's auto-pick can still
  choose it when its own recent live record is good.
- **"Balanced" was not better than "safe".** Shorting with 2x leverage didn't
  pay much during a rising market. It may help more in a long bear market.
- **The trend team was chosen after seeing that trend rules work.** That's a
  small bias. Two things reduce it: the trend family won on every coin at
  every risk level, and trend following in crypto and futures is well known
  from years of outside research. Paper trading is the real final test.
- **Futures prices.** Spot candles stand in for perpetual futures prices (they
  differ by a fraction of a percent). Real funding history is used from 2020;
  before that, Binance's default 0.01% per 8 hours.
- **Risk checks happen at each 4-hour candle.** A live bot can react faster,
  so real stops should be placed on the exchange.

Full numbers: `reports/results.csv`. Charts: `reports/report.html`.

## Copying top traders: why there's no backtest

The leaderboard copy feature can't be tested on history like the strategies
above. The exchange only publishes **today's** leaderboard, so we can't know who
was on it a year ago. Testing "copy today's winners" on their past trades would
look amazing for the wrong reason: we'd only be looking at people who survived
(survivorship bias). Many traders who topped a leaderboard later blew up and
disappeared from it. Treat copying as an experiment with small amounts.

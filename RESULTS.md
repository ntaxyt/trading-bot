# Results (plain English)

All numbers are **out-of-sample**: the bot chose its settings using only the
past, then traded months it had never seen. Fees, slippage and real futures
funding are included. Test periods: BTC and ETH April 2020 to November 2026,
BNB from June 2020, SOL from March 2023. Candles: 4 hours.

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

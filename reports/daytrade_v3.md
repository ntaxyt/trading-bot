# V3.0 day-trading research: results

*Generated 2026-12-15T16:18:37+00:00. Test window 2022-07-01 to the end of the data, walk-forward (the bot never saw the period it was tested on).*

## Bottom line

**Nothing passed all three gates.** No day-trading strategy here is good enough to risk money on. V3 stays a research lab for now, exactly as the plan said it would if this happened.

## Gate scorecard (per strategy and timeframe)

| Strategy @ timeframe | Profitable (3/4 coins) | With 2x fees | Beats 4h swing bot | PASS |
|---|:---:|:---:|:---:|:---:|
| vwap_snap@5m | no (1) | no (0) | no (0) | no |
| session_breakout@5m | no (0) | no (0) | no (0) | no |
| momentum_burst@5m | no (0) | no (0) | no (0) | no |
| sweep_reversal@5m | no (0) | no (0) | no (0) | no |
| regime_switch@5m | no (0) | no (0) | no (0) | no |
| auto@5m | no (0) | no (0) | no (0) | no |
| vwap_snap@15m | no (0) | no (0) | no (0) | no |
| session_breakout@15m | no (0) | no (0) | no (0) | no |
| momentum_burst@15m | no (0) | no (0) | no (0) | no |
| sweep_reversal@15m | no (0) | no (0) | no (0) | no |
| regime_switch@15m | no (0) | no (0) | no (0) | no |
| auto@15m | no (0) | no (0) | no (0) | no |

## 4h swing bot over the same dates (Standard profile)

| Coin | Yearly return | Worst drop |
|---|---:|---:|
| BTC | +5.8% | -19.6% |
| ETH | +3.2% | -21.5% |
| SOL | +11.2% | -12.3% |
| BNB | +8.4% | -19.2% |

## What we learned

- Best single result: vwap_snap on SOL 5m at +0.4%/yr (worst drop -8.8%). One coin is not enough: it must work on 3 of 4.
- Maker (limit) orders vs market orders: on average +7.3%/yr better with limit orders. Fees are the biggest lever in day trading.
- Before any fees, 23 of 48 results made money. Where that number is small, the strategy has no real edge at all; where it is large but the after-fee results lose, fees are what kills it.
- The walk-forward is allowed to sit out when nothing worked recently; 'sat out' time is in the JSON.

## Full table

| Strategy | TF | Coin | Yearly return | Worst drop | Trades | Fees paid (% of acct/yr) | Fees x2: yearly | Passes gates? |
|---|---|---|---:|---:|---:|---:|---:|:---:|
| vwap_snap | 5m | BTC | -1.9% | -16.1% | 91 | 2.4% | -4.7% | no |
| session_breakout | 5m | BTC | -12.2% | -48.5% | 418 | 11.0% | -23.2% | no |
| momentum_burst | 5m | BTC | -6.3% | -26.0% | 115 | 3.2% | -9.5% | no |
| sweep_reversal | 5m | BTC | -3.5% | -18.5% | 188 | 4.2% | -8.2% | no |
| regime_switch | 5m | BTC | +0.0% | +0.0% | 0 | 0.0% | +0.0% | no |
| auto | 5m | BTC | -19.0% | -63.5% | 580 | 15.4% | -32.8% | no |
| vwap_snap | 5m | ETH | -0.1% | -3.1% | 12 | 0.3% | -0.5% | no |
| session_breakout | 5m | ETH | -16.6% | -66.3% | 932 | 22.3% | -36.4% | no |
| momentum_burst | 5m | ETH | -14.9% | -52.7% | 892 | 20.6% | -32.2% | no |
| sweep_reversal | 5m | ETH | -2.6% | -13.4% | 34 | 0.9% | -3.7% | no |
| regime_switch | 5m | ETH | -2.1% | -18.1% | 265 | 4.9% | -7.1% | no |
| auto | 5m | ETH | -16.0% | -62.3% | 1469 | 33.8% | -43.0% | no |
| vwap_snap | 5m | SOL | +0.4% | -8.8% | 117 | 2.1% | -2.1% | no |
| session_breakout | 5m | SOL | -23.7% | -77.6% | 1013 | 20.6% | -40.5% | no |
| momentum_burst | 5m | SOL | -11.6% | -50.2% | 499 | 10.9% | -22.3% | no |
| sweep_reversal | 5m | SOL | -9.5% | -36.2% | 213 | 3.6% | -13.1% | no |
| regime_switch | 5m | SOL | +0.0% | +0.0% | 0 | 0.0% | +0.0% | no |
| auto | 5m | SOL | -18.2% | -68.3% | 961 | 19.5% | -35.6% | no |
| vwap_snap | 5m | BNB | -6.2% | -26.4% | 90 | 2.6% | -9.2% | no |
| session_breakout | 5m | BNB | -16.7% | -57.3% | 400 | 10.6% | -26.8% | no |
| momentum_burst | 5m | BNB | -2.9% | -15.7% | 56 | 1.4% | -4.4% | no |
| sweep_reversal | 5m | BNB | -5.6% | -25.8% | 212 | 5.6% | -12.4% | no |
| regime_switch | 5m | BNB | +0.0% | +0.0% | 0 | 0.0% | +0.0% | no |
| auto | 5m | BNB | -26.3% | -74.9% | 701 | 18.8% | -41.9% | no |
| vwap_snap | 15m | BTC | -5.6% | -24.9% | 268 | 5.1% | -11.1% | no |
| session_breakout | 15m | BTC | -8.1% | -45.7% | 751 | 13.3% | -21.2% | no |
| momentum_burst | 15m | BTC | -12.0% | -48.7% | 797 | 15.3% | -25.7% | no |
| sweep_reversal | 15m | BTC | -2.2% | -14.8% | 62 | 1.2% | -3.2% | no |
| regime_switch | 15m | BTC | -1.2% | -17.5% | 224 | 3.1% | -4.4% | no |
| auto | 15m | BTC | -16.9% | -60.8% | 1055 | 20.2% | -34.2% | no |
| vwap_snap | 15m | ETH | -7.0% | -29.4% | 103 | 1.5% | -8.6% | no |
| session_breakout | 15m | ETH | -8.9% | -58.4% | 860 | 13.3% | -21.8% | no |
| momentum_burst | 15m | ETH | -8.9% | -42.5% | 952 | 14.0% | -22.8% | no |
| sweep_reversal | 15m | ETH | -8.8% | -36.9% | 276 | 5.0% | -14.0% | no |
| regime_switch | 15m | ETH | -9.0% | -40.6% | 654 | 8.5% | -16.7% | no |
| auto | 15m | ETH | -11.2% | -62.0% | 1161 | 17.4% | -27.4% | no |
| vwap_snap | 15m | SOL | -10.2% | -39.7% | 301 | 3.5% | -14.2% | no |
| session_breakout | 15m | SOL | -8.0% | -44.0% | 1017 | 11.2% | -19.0% | no |
| momentum_burst | 15m | SOL | -5.6% | -26.6% | 406 | 4.6% | -10.6% | no |
| sweep_reversal | 15m | SOL | -10.8% | -41.5% | 290 | 3.2% | -14.0% | no |
| regime_switch | 15m | SOL | -4.3% | -34.8% | 489 | 4.6% | -9.0% | no |
| auto | 15m | SOL | -14.6% | -59.6% | 1092 | 12.0% | -25.6% | no |
| vwap_snap | 15m | BNB | -4.6% | -23.0% | 98 | 2.0% | -6.8% | no |
| session_breakout | 15m | BNB | -17.0% | -61.2% | 555 | 10.1% | -26.2% | no |
| momentum_burst | 15m | BNB | -12.2% | -50.8% | 402 | 6.9% | -18.8% | no |
| sweep_reversal | 15m | BNB | -5.6% | -27.3% | 167 | 2.9% | -8.6% | no |
| regime_switch | 15m | BNB | -2.7% | -12.6% | 46 | 1.0% | -4.0% | no |
| auto | 15m | BNB | -19.4% | -66.0% | 698 | 12.8% | -30.5% | no |

Costs: Bybit standard tier, maker 0.020% / taker 0.055% per side, 0.02% slippage on market orders. Limits: 1% risk per trade, max 2x leverage, stop on every trade, max 6 trades/day per coin, 3% daily loss cap, 4h cool-down after 3 losses in a row.

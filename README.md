# Crypto trading bot

A crypto trading bot that is **tested honestly before it touches any money**.

It downloads years of real Binance price history, tries 8 kinds of strategies
plus a machine-learning model at 4 risk levels, and keeps only what made money
on data it had **never seen**. You can then let it **paper trade** (pretend
money, live prices) to see how it does in real time.

> **Status:** research + paper trading. Real-money trading is deliberately
> not built yet. Paper trade first, then we add it with strict limits.

**Results so far:** see **[RESULTS.md](RESULTS.md)** (plain English) or open
`reports/report.html` in your browser for charts.

---

## 1. Install (one time, about 10 minutes)

1. **Install Python 3.11 or newer** from <https://www.python.org/downloads/>.
   On Windows, tick **"Add Python to PATH"** in the installer.
2. **Download this project.** On the GitHub page click the green **Code**
   button, then **Download ZIP**, and unzip it somewhere (for example your
   Desktop). Or, if you use git: `git clone https://github.com/ntaxyt/trading-bot`
3. **Open a terminal in the project folder.**
   - Windows: open the folder, click the address bar, type `cmd`, press Enter.
   - Mac: right-click the folder, choose **New Terminal at Folder**.
4. **Install the bot's tools:**
   ```
   pip install -r requirements.txt
   ```
   (If `pip` isn't found, try `python -m pip install -r requirements.txt`,
   or on Mac `pip3`.)

## 2. Use it (three commands)

| What you want | Type this |
|---|---|
| Test all strategies and see the report | `python -m tradingbot research` |
| What does the market look like right now? | `python -m tradingbot analyze BTC ETH` |
| Start paper trading with pretend $1,000 | `python -m tradingbot paper` |

- **research** downloads about 9 years of 4-hour candles for BTC, ETH, BNB and
  SOL (first run: ~10 minutes, after that it's cached), runs every test, and
  opens `reports/report.html`.
- **analyze** reads the market (trend, volatility, volume, choppy vs trending)
  and shows what each strategy and the bot's "team vote" says right now.
- **paper** keeps running and updates every 4 hours when a new candle
  closes. Leave the terminal open. Stop it with `Ctrl+C`; run the same command
  again later and it continues where it left off.

Options (add them to the end of a command):

```
--profile safe|balanced|aggressive|extreme   risk level (default: safe)
--coins BTC ETH SOL                           which coins
--balance 500                                 pretend starting money (paper)
--exchange bybit                              where to read live prices (default binance)
```

Example: `python -m tradingbot paper --profile aggressive --balance 500 --name test2`

## 3. Risk levels

| Profile | Market | Shorts? | Max leverage | Risk per trade | Daily loss limit | Kill switch |
|---|---|---|---|---|---|---|
| **safe** (default) | spot | no | 1x | 2% | 5% | -25% from peak |
| **balanced** | futures | yes | 2x | 2% | 6% | -30% |
| **aggressive** | futures | yes | 5x | 5% | 12% | -50% |
| **extreme** | futures | yes | 10x | 10% | 20% | -60% |

Every profile always has these **safety controls**:

- **Stop loss on every trade.** Position size is set so that hitting the stop
  costs about the "risk per trade" (more if the price jumps past it).
- **Daily loss limit.** Lose more than that in a day, and the bot closes
  everything until tomorrow.
- **Kill switch.** If the account falls that far below its best level, the
  bot stops. (In the tests it restarts after 30 days; in real use, you decide.)
- **Liquidation** is simulated for futures, so the tests show if leverage
  would have wiped you out.

## 4. How the strategy works (simple version)

The recommended strategy is a **"trend team"** of 5 trend-following and
breakout rules. Each one votes long (price going up), short (going down) or
out. The bot's position follows the average vote. Every 3 months each rule
re-picks its settings using only the last 2 years of data.

The idea: crypto tends to move in long trends. The bot tries to ride the big
moves and step aside (or short) in crashes, instead of predicting every wiggle.

## 5. Why you can trust the numbers (more than most)

- **No peeking at the future:** decisions use only closed candles and trade at
  the next candle's open. Automated tests check every strategy for this.
- **Real costs:** exchange fees, slippage (filling at a worse price), and real
  historical futures funding rates. Also re-tested with **double** costs.
- **Walk-forward testing:** settings are always chosen on the past and tested
  on the following months the bot hadn't seen.
- **Failed ideas are reported, not hidden:** mean reversion, regime switching
  and machine learning are in the results even though they lost.

None of this guarantees future profits. Markets change.

## 6. Going live later (the plan)

1. Paper trade for **2-4 weeks**. Compare it with the test results.
2. Choose an exchange available to you (EU options: Kraken, Bybit EU, OKX EU).
3. We add a live mode with: small fixed budget, read-only API key first, then a
   trade-only key (**never** allow withdrawals), the same safety controls, and
   alerts to your phone.
4. Start with money you could lose completely, e.g. $100-500.

## Project layout

```
tradingbot/
  data.py         download + cache Binance price and funding history
  indicators.py   market reading: trend, momentum, volatility, volume, regime
  strategies/     the 8 rule-based strategies
  ml.py           machine-learning model (walk-forward trained)
  engine.py       the trading simulator + risk profiles and safety controls
  walkforward.py  out-of-sample testing
  research.py     runs everything
  report.py       builds the HTML report
  live.py         live prices + "what would the bot do now"
  paper.py        paper trading
tests/            automated checks (run: python -m pytest)
reports/          results and report.html
```

**Data note:** history comes from Binance's free public archive
(data.binance.vision). If that site is blocked where you are, set the
environment variable `BINANCE_DATA_URL` to
`https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data`.

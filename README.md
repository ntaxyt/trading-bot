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

## 2. Use it

| What you want | Type this |
|---|---|
| Test all strategies and see the report | `python -m tradingbot research` |
| ...including memecoins / small coins | `python -m tradingbot research --basket` |
| What does the market look like now, and what would a trade risk? | `python -m tradingbot analyze` |
| Start paper trading (pretend money) | `python -m tradingbot paper` |
| How much risk am I taking right now? | `python -m tradingbot risk` |
| See your settings explained | `python -m tradingbot settings` |
| Change a setting | `python -m tradingbot set daily_max_loss 3` |
| Stop everything / start again | `python -m tradingbot pause` / `resume` |
| Memecoin basket signals now (experimental) | `python -m tradingbot basket` |

- **research** downloads about 9 years of 4-hour candles for BTC, ETH, BNB and
  SOL (first run: ~10 minutes, after that it's cached), runs every test, and
  opens `reports/report.html`.
- **analyze** reads the market (trend, volatility, volume, choppy vs trending)
  and shows what each strategy and the bot's "team vote" says right now.
- **paper** keeps running and updates every 4 hours when a new candle
  closes. Leave the terminal open. Stop it with `Ctrl+C`; run the same command
  again later and it continues where it left off.

## 3. Tell the bot what to do (your settings)

All your instructions live in one file, **`settings.toml`**, created the first
time you run any command. Open it in Notepad / TextEdit: every setting has a
one-line explanation above it. Or change things with `set`:

| Setting | Example command | What it does |
|---|---|---|
| `mode` | `set mode safe` | Risk level: safe, balanced, aggressive, extreme |
| `coins` | `set coins BTC ETH SOL` | Which coins to trade |
| `max_money` | `set max_money 500` | The most money the bot may use |
| `daily_max_loss` | `set daily_max_loss 3` | Lose 3% today, and the bot closes everything until tomorrow |
| `profit_target` | `set profit_target 2` | Up 2% today, and it locks in the gain and rests until tomorrow (0 = off) |
| `risk_per_trade` | `set risk_per_trade 1` | Max % of the account one trade can lose at its stop (0 = mode default) |
| `kill_switch` | `set kill_switch 20` | Stop completely if 20% below the best balance (0 = mode default) |
| `basket` | `set basket true` | Also follow the memecoin basket (experimental) |
| `paused` | `pause` / `resume` | Close all trades and wait / start again |

While paper trading, changes to mode, daily loss, profit target, risk and
pause apply from the next candle. Changing coins, max_money or basket needs a
fresh paper account: `python -m tradingbot paper --reset`.

**About the daily profit target:** it can only make the bot *stop* for the
day. It never adds risk to chase the target. But be aware: in the tests,
targets hurt. With a 2% target, BTC safe mode fell from +11% to +5% a year, and
aggressive mode from +36% to +9%, because the biggest gains come from a few
huge days that a target cuts short. A daily *loss* limit is useful; a profit
target mostly isn't. It's there because you asked for it.

## 4. Risk: the bot tells you what it is risking

- **Before a trade** (`analyze`): size, stop-loss price, money at risk if the
  stop is hit (amount and % of your account), liquidation price on futures,
  and a rating: LOW / MEDIUM / HIGH / VERY HIGH.
- **Every open trade** (`paper`, `risk`): the same numbers, live.
- **Your whole account:** money in trades vs your balance, what you'd lose if
  every stop hit at once, **how much of today's loss limit is used and how much
  room is left**, progress to your profit target, and how bad things got for
  this mode in the tests (worst day, a "1 day in 100" bad day, worst drop).

Rating rules: LOW = under 1% of the account at risk and no leverage; MEDIUM =
up to 3% or up to 3x; HIGH = up to 5% or up to 5x; VERY HIGH = more.

## 5. Telegram (optional): alerts and commands from your phone

1. In Telegram, message **@BotFather**, send `/newbot`, follow the steps, copy the token.
2. `python -m tradingbot set telegram_token PASTE_TOKEN_HERE`
3. Start `python -m tradingbot paper` and send `/start` to your new bot. It replies with your chat id.
4. `python -m tradingbot set telegram_chat_id THAT_NUMBER`

Now you get a message when the bot opens/closes a trade, hits a stop, reaches
the daily limit or target, or trips the kill switch. Commands: `/status`,
`/risk`, `/settings`, `/pause`, `/resume`, `/set daily_max_loss 3`,
`/set profit_target 2`, `/set mode safe`, `/help`. Only your chat id is
obeyed. Keep the token secret. The paper trader has to be running (computer
on) for Telegram to work.

Other options: `--exchange bybit` (where to read live prices), `--name test2`
(a second paper account), `--offline` (use downloaded history only).

## 6. Risk levels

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

## 7. How the strategy works (simple version)

The recommended strategy is a **"trend team"** of 5 trend-following and
breakout rules. Each one votes long (price going up), short (going down) or
out. The bot's position follows the average vote. Every 3 months each rule
re-picks its settings using only the last 2 years of data.

The idea: crypto tends to move in long trends. The bot tries to ride the big
moves and step aside (or short) in crashes, instead of predicting every wiggle.

## 8. Why you can trust the numbers (more than most)

- **No peeking at the future:** decisions use only closed candles and trade at
  the next candle's open. Automated tests check every strategy for this.
- **Real costs:** exchange fees, slippage (filling at a worse price), and real
  historical futures funding rates. Also re-tested with **double** costs.
- **Walk-forward testing:** settings are always chosen on the past and tested
  on the following months the bot hadn't seen.
- **Failed ideas are reported, not hidden:** mean reversion, regime switching
  and machine learning are in the results even though they lost.

None of this guarantees future profits. Markets change.

## Memecoins and small coins (experimental)

`research --basket` tests 34 memecoins and small coins **including ones that
crashed or were delisted** (LUNA, FTT, WAVES, ...), with a liquidity filter
(60+ days listed, $10M+ daily volume), 0.3% slippage, max 20% per coin and max
3x leverage. Result: small profits that mostly vanished with doubled fees. See
RESULTS.md. `basket` shows what it would hold now; `set basket true` reserves
`basket_share`% of your money for it.

## 9. Going live later (the plan)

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
  basket.py       memecoin / small-coin basket
  live.py         live prices + "what would the bot do now"
  paper.py        paper trading
  risk.py         risk numbers and ratings
  settings.py     your settings file and the set command
  telegram.py     optional phone alerts and commands
tests/            automated checks (run: python -m pytest)
reports/          results and report.html
```

**Data note:** history comes from Binance's free public archive
(data.binance.vision). If that site is blocked where you are, set the
environment variable `BINANCE_DATA_URL` to
`https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data`.

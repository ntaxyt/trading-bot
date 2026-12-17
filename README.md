# Crypto trading bot

A crypto trading bot that is **tested honestly before it touches any money**.

It downloads years of real Binance price history, tries 8 kinds of strategies
plus a machine-learning model at 4 risk levels, and keeps only what made money
on data it had **never seen**. You can then let it **paper trade** (pretend
money, live prices) to see how it does in real time.

> **Status:** dashboard, paper trading and real-money trading on Bybit
> (off by default, testnet first). Paper trade first.

**Results so far:** see **[RESULTS.md](RESULTS.md)** (plain English) or open
`reports/report.html` in your browser for charts.

---

## 1. Start it (no commands needed)

1. **Download this project.** On the GitHub page click the green **Code**
   button, then **Download ZIP**, and unzip it (for example on your Desktop).
2. Double-click the launcher for your computer (both are in the same folder):

   | | Mac | Windows |
   |---|---|---|
   | Double-click | **`Start Trading Bot.command`** | **`Start Trading Bot.bat`** |
   | First time blocked? | Right-click it > **Open** > **Open** | "Windows protected your PC": **More info** > **Run anyway** |
   | No Python yet? | It opens python.org: install, then double-click again | It opens python.org: install, **tick "Add python.exe to PATH"**, then double-click again |

3. The first start installs everything by itself (2-5 minutes, only once).
4. Your browser opens the **dashboard** at `http://127.0.0.1:8765`. It only
   works on your own computer; nobody else can open it.

**Using both a Mac and a Windows PC?** Each computer keeps its own settings,
paper account and keys (they're local files, never uploaded). Run the bot on
**one** computer at a time when real money is on, so two copies don't trade
the same account.

Keep the little terminal window open while the bot runs. Closing it stops
the bot (paper trades continue where they left off next time).

## 2. The dashboard

Everything is done by clicking:

- **Today light** green / amber / red: how today is going vs your daily limit,
  plus a **market light** (calm / trending / wild).
- **Balance and P&L**, a chart, and **trades** with a risk rating on each one.
- **Today's risk vs your limit**, in money and percent.
- **Controls:** risk profile (Conservative → Maximum Growth), coins, max money, daily max loss,
  profit target, pause / resume, and the **real-money switch**.
- **Calendar** of green and red days.
- **Top traders** (live from Hyperliquid's public leaderboard): profiles,
  win rate, worst drop, open positions, a **bot-or-human estimate**, an
  optional **Copy** button, and caution flags for coins where bots seem to
  drive the action. All "bot" labels are estimates, not facts.
- **Achievements** for paper and real money (with secret ones), progress
  bars, and your own goals. They reward steady, careful trading, never risk.
- **Home** (opens first): a greeting, today's date and a live clock, today's and total profit or loss,
  your last 7 days, and the big **Start / Stop** button that says what the bot is doing right now.
- **Paper | Real** switch (top right): a small switch that shows which money you're in. Real mode
  gives the screen a subtle red tint (amber for testnet practice) and always asks you to confirm.
- **Journal:** the bot remembers every day (saved on your computer in `journal/`). Click a day for its
  outline: profit or loss, every trade and why, safety events, market mood, and the settings that day.
- **Discover:** a coin scanner with thousands of coins from Binance, Bybit, OKX, KuCoin, Gate, Kraken,
  Coinbase and MEXC plus CoinGecko. Search any coin, see a trend score and risk, and add Bybit coins.
- **Data sources:** every panel shows when it last updated and where its data came from.
- **Keyboard shortcuts:** press `?` in the dashboard. ⌘ on Mac, Ctrl on Windows (⌘/Ctrl K search,
  ⌘/Ctrl Enter start/stop, 1-5 pages, T theme). Swipe left/right with two fingers to change pages.
- **Customize** (top right): your name, dark / ultra-dark (OLED) / light theme, accent and
  green/red day colours, drag panels around or hide them, favourite coins,
  and saved presets.
- **Settings:** API keys, Telegram, and the research report.

**Real money:** see **[LIVE_TRADING.md](LIVE_TRADING.md)** for a step-by-step
guide to a safe Bybit key (trade-only, IP-locked) and testnet practice.

### For advanced users: commands

The dashboard covers all of this, but commands still work from a terminal in
the project folder (after `pip install -r requirements.txt`):

| What you want | Type this |
|---|---|
| Open the dashboard | `python -m tradingbot` |
| Test all strategies and see the report | `python -m tradingbot research` (`--basket` for small coins) |
| What does the market look like now? | `python -m tradingbot analyze` |
| Paper trading without the dashboard | `python -m tradingbot paper` |
| Risk right now | `python -m tradingbot risk` |
| Settings | `python -m tradingbot settings` / `set daily_max_loss 3` |
| Stop everything / start again | `python -m tradingbot pause` / `resume` |

## 3. Tell the bot what to do (your settings)

All your instructions live in one file, **`settings.toml`**, created the first
time you run any command. Open it in Notepad / TextEdit: every setting has a
one-line explanation above it. Or change things with `set`:

| Setting | Example command | What it does |
|---|---|---|
| `mode` | `set mode standard` | Risk profile: Conservative, Standard, Growth, Maximum Growth |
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
`/set profit_target 2`, `/set mode standard`, `/help`. Only your chat id is
obeyed. Keep the token secret. The paper trader has to be running (computer
on) for Telegram to work.

Other options: `--exchange bybit` (where to read live prices), `--name test2`
(a second paper account), `--offline` (use downloaded history only).

## 6. Risk profiles

| Profile | Market | Shorts? | Max leverage | Risk per trade | Daily loss limit | Kill switch |
|---|---|---|---|---|---|---|
| **Conservative** (safe, default) | spot | no | 1x | 2% | 5% | -25% from peak |
| **Standard** (balanced) | futures | yes | 2x | 2% | 6% | -30% |
| **Growth** (aggressive) | futures | yes | 5x | 5% | 12% | -50% |
| **Maximum Growth** (extreme) | futures | yes | 10x | 10% | 20% | -60% |

Every profile always has these **safety controls**:

- **Stop loss on every trade.** Position size is set so that hitting the stop
  costs about the "risk per trade" (more if the price jumps past it).
  Risk per trade is a % of **each coin's share**: with 20 coins, "2% per trade"
  is 2% of one twentieth of the money, so if every stop hit at once you would
  lose about 2% of the whole account. The dashboard's risk chip and "Risk right
  now" panel show this live, in USDT and €.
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

## If anything goes wrong: it fixes itself

Open **Bot status > Health check**. Every repair shows there in plain words (✓ fixed, ✕ needs you),
as a pop-up, in Activity, and on Telegram if you set it up.

* **Watchdog** (turn it on in Health check): restarts the bot if it crashes or freezes, and starts
  it when you log in. Mac: a login item (launchd). Windows: a logon task.
* **Crash or freeze**: started again within seconds. Open trades keep their stop losses on the exchange.
* **Real money after a restart**: no new real trades until the health check passes (exchange
  connected, live prices, enough disk) and every open trade's stop loss is re-confirmed.
* **Damaged files**: restored from the last good copy (a backup plus a week of daily copies).
* **Broken Python setup / missing packages**: reinstalled, or rebuilt from scratch.
* **Bad update**: if a new version won't start or fails its health check, the old one comes back.
* **Internet or exchange down**: waits and tries again (up to every 10 minutes) instead of switching off.
* **Big logs / full disk**: logs rotate; old leftovers are removed when space runs low.
* **Phone link (Tailscale) drops**: reconnected automatically.
* **Port busy / stale lock**: a frozen old copy is stopped; another program on the port gets the
  dashboard moved to the next free port.

Pressing **Quit** really stops the bot: the watchdog waits until you open it again.

## Memecoins and small coins (experimental)

`research --basket` tests 34 memecoins and small coins **including ones that
crashed or were delisted** (LUNA, FTT, WAVES, ...), with a liquidity filter
(60+ days listed, $10M+ daily volume), 0.3% slippage, max 20% per coin and max
3x leverage. Result: small profits that mostly vanished with doubled fees. See
RESULTS.md. `basket` shows what it would hold now; `set basket true` reserves
`basket_share`% of your money for it.

## 9. Going live (the plan)

1. Paper trade for **2-4 weeks**. Compare it with the test results.
2. Practise on the **Bybit testnet** (fake money, real exchange).
3. Real money with a small amount you could lose completely, e.g. €100-300,
   mode safe. Guide: [LIVE_TRADING.md](LIVE_TRADING.md).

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
  app.py          the dashboard server (localhost only) + background loop
  dashboard.html  the dashboard page
  broker.py       Bybit connection (refuses keys that can withdraw)
  live_trader.py  real-money trading with all limits and exchange stop losses
  traders.py      top traders, profiles, bot-or-human estimate
  copytrade.py    optional copy trading
  achievements.py achievements and goals
tests/            automated checks (run: python -m pytest)
reports/          results and report.html
```

**Data note:** the dashboard gets about 3 years of 4-hour candles from a
public exchange API (Binance, then Bybit, then OKX: whichever answers) in a few
seconds, saves them in `data/`, and keeps working with saved data if the internet
drops. The research report uses Binance's free 9-year archive
(data.binance.vision). If that site is blocked where you are, set the
environment variable `BINANCE_DATA_URL` to
`https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data`.

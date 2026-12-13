# Real-money trading: safe setup (beginner guide)

The bot can trade on **Bybit** (bybit.com) or **Bybit EU** (bybit.eu).
It's **off** until you switch it on in the dashboard and type YES. Practise on
the **testnet** (fake money on a real exchange) first.

## The safety rules built into the bot

- Your keys are saved only in a file called `.env` in the bot folder, on your
  computer. They are never uploaded, printed or logged.
- The bot **refuses to run** if your key can withdraw money.
- Every trade gets a **stop loss placed on the exchange**, so it protects you
  even if your computer or internet goes off.
- Your **daily max loss**, **profit target** and **kill switch** are checked
  every minute. The kill switch closes everything and turns real-money
  trading **off** until you turn it on again.
- It never uses more than your **max money**.
- If your account can't use futures/leverage (some EU accounts), it uses
  **spot only**: no leverage, no short selling.
- Switching off: by default the bot stops opening trades and leaves open ones
  with their stop losses. In Settings > Exchange you can choose "Close all
  trades" instead, or tick the box when you switch off.

**Tip:** keep only the bot's money in that Bybit account (or make a Bybit
*sub-account* just for the bot). The limits are measured on the account's
total balance.

## Step 1: practise with fake money on Bybit

Paper mode (the default) needs no key at all. This step practises on Bybit
itself, with fake money, before any real money.

**Easiest: Demo Trading (inside your normal Bybit or Bybit EU account)**
1. Log in on the Bybit website, open the account menu and switch to **Demo Trading**.
2. While in Demo Trading, open the account menu > **API** and create a key there
   (same screens as Step 2). This key only works with demo money.
3. In the dashboard: **Settings > Exchange & keys**: pick your exchange,
   Exchange money **Practice**, Practice type **Demo trading**, then paste the key
   under **Practice key** and press **Save practice key**, then **Test**.
4. Switch to **Real** at the top, type YES. With "Practice" chosen, it still uses fake money.

**Alternative: the testnet site** (testnet.bybit.com, a separate sign-up with free
test USDT). Choose Practice type **Testnet site** and save that key as the practice key.

The bot keeps the practice key and the real-money key separately, so you never
have to paste them again when you switch.

## Step 2: create a safe API key

Bybit's screens change sometimes, so names may differ slightly.

1. Log in on the **website** (keys can't be made in the app). Click your
   profile icon (top right) > **API** (API Management).
2. Click **Create New Key** > **System-generated API Keys**.
3. Choose **API Transaction** (connect your own program), and **Read-Write**.
4. **IP restriction: choose "Only IPs with permissions granted"** and enter
   your computer's public IP address. To find it, search "what is my IP" in
   your browser on the computer that runs the bot. This means a stolen key is
   useless anywhere else. (Bybit also expires keys without an IP lock after a
   few months.)
5. Permissions: tick **only** the trading ones:
   - Contracts / Derivatives / Unified Trading: **Orders** and **Positions** (or "Trade")
   - Spot: **Trade**
   - **Leave everything under Wallet / Assets / Withdrawal / Transfer UNTICKED.**
6. Confirm with your 2FA code. Copy the **API key** and **secret** (the
   secret is shown once).
7. Paste both into the dashboard: **Settings > Exchange & keys > Save keys**.

If your home IP address changes (some internet providers do this), the key
stops working and the dashboard shows a connection error. Edit the key on
Bybit and put in your new IP.

## Step 3: going to real money

1. Make a key on your real Bybit (or Bybit EU) account, the same way.
2. Dashboard: Settings > Exchange & keys: pick your exchange, set practice
   mode to **REAL money**, paste the new key, save.
3. Set **max money** small to start (e.g. 100-300) and keep mode **safe**.
4. Turn ON and type YES. Telegram alerts are recommended (Settings > Telegram).

## Copying top traders

In the **Top traders** panel, click a trader to see their profile: results,
win rate, worst drop, open positions and a **bot-or-human estimate**. **Copy**
is off by default. If you switch it on for a trader:

- you choose what share of your max money they get (1-50%),
- you see a risk rating first and type YES,
- only their **next** trades are copied, scaled to your money and capped at
  your mode's leverage (spot-only accounts: long only),
- each copied trade gets a stop loss, and your daily limit and kill switch
  close copied trades too,
- coins your own bot trades are skipped (one account holds one position per coin),
- copying only runs while real-money trading is on (testnet works for practice).

We **can't backtest** "copy the leaderboard winners": the exchange only shows
today's leaderboard, not who was on it in the past. Leaderboards suffer
badly from survivorship bias, since you only see the people who haven't blown
up yet. Treat copying as an experiment with small amounts.

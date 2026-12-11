# Pro license server and product page

The free bot does paper trading and Bybit testnet. Real-money trading needs a
Pro license key. This folder is the small website that sells and checks keys.

## What it does
- `/`: the product page, with a free in-browser demo trader and pricing.
- Buy button: goes to the payment provider's hosted checkout (or a fake
  checkout in test mode). The provider handles cards, receipts and EU VAT.
- After payment the provider sends a signed webhook here. The server makes a
  signed license key and shows it on `/thanks`.
- The bot checks in daily: refunded keys stop working, monthly keys renew
  automatically, max 3 computers per key. If the server is offline, the bot
  keeps working on the signed key alone.

## Settings (environment variables)
| Name | What |
|---|---|
| `LICENSE_PRIVATE_KEY` | Signs keys. Kept in the project's private files, never in git. |
| `PAYMENT_PROVIDER` | `test` (default, no real money), `lemonsqueezy` or `stripe` |
| `WEBHOOK_SECRET` | The signing secret from the provider's webhook settings |
| `CHECKOUT_URL_MONTHLY`, `CHECKOUT_URL_LIFETIME` | Hosted checkout links from the provider |
| `LIFETIME_VARIANT_IDS` | Lemon Squeezy only: variant id(s) of the lifetime product |
| `PRICE_MONTHLY`, `PRICE_LIFETIME` | Shown on the page, e.g. `€19/month`, `€149 once` |
| `ADMIN_TOKEN` | Lets you issue/revoke keys by hand via `/api/admin/*` |
| `DOWNLOAD_URL`, `SUPPORT_EMAIL` | Shown on the page |
| `DB_PATH` | SQLite file. Needs a persistent disk when hosted. |

Webhook URL to give the provider: `https://<your-site>/webhook/lemonsqueezy` or `/webhook/stripe`.
Success/redirect URL: `https://<your-site>/thanks`.

The bot finds the server through `TB_LICENSE_SERVER` (or the `LICENSE_SERVER`
constant in `tradingbot/license.py`, set once the site is online).

## Run locally (test mode)
`python -m license_server serve` then open http://localhost:8080

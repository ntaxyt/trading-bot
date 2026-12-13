"""Connection to the exchange for real-money trading.

`BybitBroker` talks to Bybit (global) or Bybit EU through ccxt.
`FakeBroker` is a pretend exchange used by the automated tests.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class KeyCheck:
    ok: bool
    problems: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    futures_ok: bool = False
    ip_locked: bool = False


class Broker:
    market = "spot"      # "spot" or "futures"

    def check(self, coins) -> KeyCheck: ...
    def equity(self, coins) -> float: ...
    def price(self, coin) -> float: ...
    def position(self, coin) -> float: ...           # signed quantity in coins
    def order(self, coin, qty, reduce_only=False, price=None) -> dict: ...  # qty > 0 buy, < 0 sell
    def place_stop(self, coin, qty, stop_price) -> dict: ...  # qty = position to protect (signed)
    def cancel_all(self, coin) -> None: ...
    def round_qty(self, coin, qty) -> float: return qty
    def min_qty(self, coin) -> float: return 0.0


class BybitBroker(Broker):
    def __init__(self, key, secret, testnet=True, eu=False, market="futures", practice="demo"):
        import ccxt
        self.demo = bool(testnet) and practice == "demo"
        self.market = market

        def build(cls):
            ex = cls({"apiKey": key, "secret": secret, "enableRateLimit": True,
                      "options": {"defaultType": "swap" if market == "futures" else "spot"}})
            if self.demo:
                ex.enable_demo_trading(True)   # Bybit "Demo Trading": fake money inside your normal account
            elif testnet:
                ex.set_sandbox_mode(True)      # the separate testnet.bybit.com site
            return ex

        self.ex = build(ccxt.bybiteu if eu else ccxt.bybit)
        try:
            self.ex.load_markets()
        except ccxt.NetworkError:
            if not (eu and testnet):
                raise
            # Practice servers may only exist on the global domain: same keys, same fake money.
            self.ex = build(ccxt.bybit)
            self.ex.load_markets()

    def sym(self, coin):
        return f"{coin}/USDT:USDT" if self.market == "futures" else f"{coin}/USDT"

    def check(self, coins) -> KeyCheck:
        kc = KeyCheck(ok=True)
        try:
            info = self.ex.private_get_v5_user_query_api()["result"]
        except Exception:  # noqa: BLE001
            if not self.demo:
                raise
            # Demo accounts can't move money anywhere, and Bybit may not answer this there.
            info = {"permissions": {"ContractTrade": ["Order", "Position"]}, "ips": ["demo"]}
        perms = info.get("permissions", {})
        if "Withdraw" in perms.get("Wallet", []):
            kc.problems.append("This API key can WITHDRAW money. Create a new key without the Withdraw permission.")
        if str(info.get("readOnly")) == "1":
            kc.problems.append("This API key is read-only, so it cannot place trades.")
        ips = info.get("ips") or []
        kc.ip_locked = bool(ips) and ips != ["*"]
        if not kc.ip_locked:
            kc.warnings.append("This key is not locked to your IP address. Strongly recommended: lock it (see LIVE_TRADING.md).")
        has_deriv = bool(perms.get("ContractTrade") or perms.get("Derivatives"))
        kc.futures_ok = has_deriv and all(
            f"{c}/USDT:USDT" in self.ex.markets and self.ex.markets[f"{c}/USDT:USDT"].get("active", True)
            for c in coins)
        if not any(f"{c}/USDT" in self.ex.markets for c in coins):
            kc.problems.append("None of your coins trade against USDT on this exchange.")
        kc.ok = not kc.problems
        return kc

    def equity(self, coins) -> float:
        bal = self.ex.fetch_balance()
        total = float(bal.get("total", {}).get("USDT") or 0.0)
        if self.market == "spot":
            for c in coins:
                q = float(bal.get("total", {}).get(c) or 0.0)
                if q:
                    total += q * self.price(c)
        return total

    def price(self, coin) -> float:
        return float(self.ex.fetch_ticker(self.sym(coin))["last"])

    def position(self, coin) -> float:
        if self.market == "spot":
            bal = self.ex.fetch_balance()
            q = float(bal.get("total", {}).get(coin) or 0.0)
            return q if q >= self.min_qty(coin) else 0.0
        for p in self.ex.fetch_positions([self.sym(coin)]):
            n = float(p.get("contracts") or 0.0) * float(p.get("contractSize") or 1.0)
            if n:
                return n if p.get("side") == "long" else -n
        return 0.0

    def round_qty(self, coin, qty):
        return float(self.ex.amount_to_precision(self.sym(coin), abs(qty))) * (1 if qty > 0 else -1)

    def balances(self) -> list[dict]:
        """Every coin in the account with its amount and USDT value (read-only)."""
        bal = self.ex.fetch_balance()
        out = []
        for coin, qty in (bal.get("total") or {}).items():
            qty = float(qty or 0)
            if qty <= 0:
                continue
            if coin in ("USDT", "USDC"):
                px = 1.0
            else:
                try:
                    px = float(self.ex.fetch_ticker(f"{coin}/USDT")["last"])
                except Exception:
                    px = 0.0
            out.append({"coin": coin, "qty": qty, "free": float((bal.get("free") or {}).get(coin) or 0),
                        "price": px, "usdt": qty * px})
        return sorted(out, key=lambda r: -r["usdt"])

    def deposit_address(self, coin, network=None) -> dict:
        params = {"network": network} if network else {}
        a = self.ex.fetch_deposit_address(coin, params)
        return {"coin": coin, "address": a.get("address"), "tag": a.get("tag"), "network": a.get("network") or network}

    def min_qty(self, coin):
        m = self.ex.markets[self.sym(coin)]
        return float((m.get("limits", {}).get("amount", {}) or {}).get("min") or 0.0)

    def set_leverage(self, coin, lev):
        if self.market == "futures":
            try:
                self.ex.set_leverage(max(1, math.ceil(lev)), self.sym(coin))
            except Exception:
                pass  # already set, or not allowed: sizing still limits exposure

    def order(self, coin, qty, reduce_only=False, price=None):
        side = "buy" if qty > 0 else "sell"
        params = {"reduceOnly": True} if (reduce_only and self.market == "futures") else {}
        px = price if (self.market == "spot" and side == "buy") else None
        return self.ex.create_order(self.sym(coin), "market", side, abs(qty), px, params)

    def place_stop(self, coin, qty, stop_price):
        side = "sell" if qty > 0 else "buy"
        params = {"stopLossPrice": stop_price}
        if self.market == "futures":
            params["reduceOnly"] = True
        return self.ex.create_order(self.sym(coin), "market", side, abs(qty), None, params)

    def cancel_all(self, coin):
        for params in ({}, {"trigger": True}):
            try:
                self.ex.cancel_all_orders(self.sym(coin), params)
            except Exception:
                pass


class FakeBroker(Broker):
    """In-memory exchange for tests. Fills at the given price, no fees."""

    def __init__(self, prices, cash=1000.0, market="futures", can_withdraw=False, ips=("1.2.3.4",)):
        self.prices, self.cash, self.market = dict(prices), cash, market
        self.pos, self.stops, self.orders = {}, {}, []
        self.can_withdraw, self.ips = can_withdraw, list(ips)

    def check(self, coins):
        kc = KeyCheck(ok=not self.can_withdraw, futures_ok=self.market == "futures",
                      ip_locked=self.ips != ["*"])
        if self.can_withdraw:
            kc.problems.append("This API key can WITHDRAW money.")
        return kc

    def equity(self, coins):
        return self.cash + sum(q * self.prices[c] for c, q in self.pos.items())

    def price(self, coin):
        return self.prices[coin]

    def position(self, coin):
        return self.pos.get(coin, 0.0)

    def order(self, coin, qty, reduce_only=False, price=None):
        if self.market == "spot" and self.pos.get(coin, 0.0) + qty < -1e-12:
            raise ValueError("spot cannot go short")
        self.pos[coin] = self.pos.get(coin, 0.0) + qty
        self.cash -= qty * self.prices[coin]
        self.orders.append((coin, qty, reduce_only))
        return {"id": str(len(self.orders))}

    def place_stop(self, coin, qty, stop_price):
        self.stops[coin] = (qty, stop_price)
        return {"id": "stop"}

    def cancel_all(self, coin):
        self.stops.pop(coin, None)

    def balances(self):
        out = [{"coin": "USDT", "qty": self.cash, "free": self.cash, "price": 1.0, "usdt": self.cash}]
        for c, q in self.pos.items():
            if q:
                out.append({"coin": c, "qty": q, "free": q, "price": self.prices[c], "usdt": q * self.prices[c]})
        return out

    def deposit_address(self, coin, network=None):
        return {"coin": coin, "address": "TEST-" + coin + "-ADDRESS", "tag": None, "network": network or coin}

    def move_price(self, coin, new_price):
        """Test helper: move the price and trigger the stop like the exchange would."""
        self.prices[coin] = new_price
        st = self.stops.get(coin)
        if st and self.pos.get(coin):
            q, sp = st
            if (q > 0 and new_price <= sp) or (q < 0 and new_price >= sp):
                self.order(coin, -self.pos[coin], reduce_only=True)
                self.stops.pop(coin)

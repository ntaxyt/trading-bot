import base64
import hashlib
import hmac
import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from license_server.server import Config, LicenseService, make_handler
from tradingbot import license as L
from tradingbot import settings as S
from tradingbot.broker import FakeBroker
from tradingbot.live_trader import LiveTrader
from tests.test_backtest import make_df


def keypair():
    k = Ed25519PrivateKey.generate()
    b = lambda x: base64.urlsafe_b64encode(x).decode()
    return (b(k.private_bytes(ser.Encoding.Raw, ser.PrivateFormat.Raw, ser.NoEncryption())),
            b(k.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)))


PRIV, PUB = keypair()


@pytest.fixture
def svc(tmp_path):
    cfg = Config({"LICENSE_PRIVATE_KEY": PRIV, "LICENSE_PUBLIC_KEY": PUB, "WEBHOOK_SECRET": "whsec_test",
                  "DB_PATH": str(tmp_path / "l.db"), "LIFETIME_VARIANT_IDS": "777", "MAX_MACHINES": "2"})
    return LicenseService(cfg)


# ------------------------------------------------------------------ keys

def test_valid_key_decodes():
    key = L.sign({"id": "a", "email": "x@y.z", "plan": "lifetime", "exp": 0}, PRIV)
    assert L.decode(key, PUB)["email"] == "x@y.z"


def test_forged_or_edited_keys_fail():
    other_priv, _ = keypair()
    with pytest.raises(L.LicenseError):
        L.decode(L.sign({"plan": "lifetime"}, other_priv), PUB)  # signed by someone else
    key = L.sign({"plan": "monthly", "exp": 100}, PRIV)
    data, sig = key[len(L.PREFIX):].split(".")
    edited = L.PREFIX + L._b64e(json.dumps({"plan": "monthly", "exp": 0}).encode()) + "." + sig
    with pytest.raises(L.LicenseError):
        L.decode(edited, PUB)
    for junk in ("", "hello", "TBPRO-abc", "TBPRO-a.b"):
        with pytest.raises(L.LicenseError):
            L.decode(junk, PUB)


def test_expired_key_fails():
    key = L.sign({"plan": "monthly", "exp": time.time() - 10}, PRIV)
    with pytest.raises(L.LicenseError, match="expired"):
        L.decode(key, PUB)


def test_builtin_public_key_is_valid():
    with pytest.raises(L.LicenseError, match="not valid"):
        L.decode(L.sign({"plan": "lifetime"}, PRIV))  # test key isn't the real one


def test_license_file_offline(tmp_path):
    lic = L.License(tmp_path / "license.json", PUB, server="")
    assert not lic.is_pro()
    with pytest.raises(L.LicenseError):
        lic.activate("TBPRO-nope.nope")
    lic.activate(L.sign({"plan": "lifetime", "email": "a@b.c", "exp": 0}, PRIV))
    assert lic.is_pro() and lic.status()["email"] == "a@b.c"
    lic.remove()
    assert not lic.is_pro()


def test_server_unreachable_still_activates(tmp_path):
    def down(*a, **k):
        raise OSError("offline")
    lic = L.License(tmp_path / "license.json", PUB, server="http://x", post=down)
    lic.activate(L.sign({"plan": "lifetime", "exp": 0}, PRIV))
    lic.check_in(force=True)
    assert lic.is_pro()


# ------------------------------------------------------------------ live trading lock

@pytest.fixture
def live(tmp_path):
    sp = tmp_path / "settings.toml"
    s = S.defaults()
    s.update(coins=["BTC"], max_money=1000.0, mode="balanced")
    S.save(s, sp)
    df = make_df(2000, seed=3)
    broker = FakeBroker({"BTC": float(df.close.iloc[-1])}, cash=1000.0, market="futures")
    box = {"pro": False}
    msgs = []
    lt = LiveTrader(broker_factory=lambda s, m: broker, data_fn=lambda c, s: df, signal_fn=lambda d, p: 1.0,
                    notify=msgs.append, state_dir=tmp_path / "live", settings_path=sp,
                    license_fn=lambda: box["pro"])
    return lt, broker, sp, box, msgs


def test_testnet_is_free(live):
    lt, broker, sp, _, _ = live
    S.set_value("live_enabled", "true", sp, confirmed=True)
    lt.monitor(); lt.on_candle()
    assert broker.orders


def test_real_money_locked_without_pro(live):
    lt, broker, sp, _, msgs = live
    S.set_value("live_testnet", "false", sp)
    S.set_value("live_enabled", "true", sp, confirmed=True)
    lt.monitor(); lt.on_candle()
    assert broker.orders == []
    assert not S.load(sp)["live_enabled"]
    assert any("Pro" in m for m in msgs)


def test_real_money_works_with_pro(live):
    lt, broker, sp, box, _ = live
    box["pro"] = True
    S.set_value("live_testnet", "false", sp)
    S.set_value("live_enabled", "true", sp, confirmed=True)
    lt.monitor(); lt.on_candle()
    assert broker.orders


def test_license_lost_mid_session_stops_trading(live):
    lt, broker, sp, box, _ = live
    box["pro"] = True
    S.set_value("live_testnet", "false", sp)
    S.set_value("live_enabled", "true", sp, confirmed=True)
    lt.monitor()
    box["pro"] = False
    n = len(broker.orders)
    lt.on_candle()
    assert len(broker.orders) == n
    lt.monitor()
    assert not S.load(sp)["live_enabled"]


# ------------------------------------------------------------------ server

def test_issue_check_and_machine_limit(svc):
    row = svc.issue("a@b.c", "lifetime")
    assert svc.check(row["key"], "m1")["ok"]
    assert svc.check(row["key"], "m2")["ok"]
    assert svc.check(row["key"], "m1")["ok"]  # same computer again is fine
    r = svc.check(row["key"], "m3")
    assert not r["ok"] and "2 computers" in r["message"]


def test_revoked_key_refused(svc):
    row = svc.issue("a@b.c", "lifetime")
    svc.revoke(lid=row["id"])
    r = svc.check(row["key"], "m1", renew=True)
    assert not r["ok"] and r["revoked"]


def test_monthly_renewal_and_end(svc):
    row = svc.issue("a@b.c", "monthly", sub_id="sub_1", paid_until=time.time() - 10 * 86400)
    assert not svc.check(row["key"], "m", renew=True)["ok"]  # unpaid past grace
    svc.extend("sub_1", time.time() + 30 * 86400)
    r = svc.check(row["key"], "m", renew=True)
    assert r["ok"] and L.decode(r["key"], PUB)["exp"] > time.time() + 29 * 86400


def test_lemonsqueezy_webhook_flow(svc):
    body = json.dumps({"meta": {"event_name": "order_created", "custom_data": {"ref": "r" * 32}},
                       "data": {"id": "55", "attributes": {"status": "paid", "user_email": "buyer@x.com",
                                                           "first_order_item": {"variant_id": 777}}}}).encode()
    good = {"X-Signature": hmac.new(b"whsec_test", body, hashlib.sha256).hexdigest()}
    assert svc.verify("lemonsqueezy", body, good)
    assert not svc.verify("lemonsqueezy", body, {"X-Signature": "00"})
    assert svc.webhook("lemonsqueezy", json.loads(body)) == "lifetime issued"
    assert svc.webhook("lemonsqueezy", json.loads(body)) == "duplicate"
    c = svc.claim("r" * 32)
    assert c["email"] == "buyer@x.com" and L.decode(c["key"], PUB)["plan"] == "lifetime"
    refund = {"meta": {"event_name": "order_refunded"}, "data": {"id": "55", "attributes": {}}}
    svc.webhook("lemonsqueezy", refund)
    assert svc.claim("r" * 32) is None


def test_stripe_webhook_flow(svc):
    ev = {"id": "evt_1", "type": "checkout.session.completed",
          "data": {"object": {"mode": "subscription", "payment_status": "paid", "client_reference_id": "s" * 32,
                              "customer_details": {"email": "b@x.com"}, "subscription": "sub_9"}}}
    body = json.dumps(ev).encode()
    t = str(int(time.time()))
    sig = hmac.new(b"whsec_test", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    assert svc.verify("stripe", body, {"Stripe-Signature": f"t={t},v1={sig}"})
    assert not svc.verify("stripe", body, {"Stripe-Signature": f"t=1,v1={sig}"})  # too old
    assert svc.webhook("stripe", ev) == "monthly issued"
    key = svc.claim("s" * 32)["key"]
    svc.webhook("stripe", {"id": "evt_2", "type": "customer.subscription.deleted", "data": {"object": {"id": "sub_9"}}})
    assert not svc.check(key, "m")["ok"]


def test_end_to_end_test_checkout(tmp_path, monkeypatch):
    cfg = Config({"LICENSE_PRIVATE_KEY": PRIV, "LICENSE_PUBLIC_KEY": PUB, "DB_PATH": str(tmp_path / "e.db")})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(LicenseService(cfg)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert b"Trading Bot" in urllib.request.urlopen(base + "/").read()
        ref = "z" * 32
        url = json.loads(urllib.request.urlopen(f"{base}/api/checkout?plan=lifetime&ref={ref}").read())["url"]
        urllib.request.urlopen(base + url)  # fake payment, follows redirect to /thanks
        key = json.loads(urllib.request.urlopen(f"{base}/api/claim?ref={ref}").read())["key"]
        lic = L.License(tmp_path / "license.json", PUB, server=base)
        assert "Pro unlocked" in lic.activate(key)
        assert lic.is_pro()
        req = urllib.request.Request(base + "/webhook/stripe", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(req)  # webhooks need a valid signature
    finally:
        srv.shutdown()

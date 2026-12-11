"""License server + product page for Trading Bot Pro.

It does four things:
1. Serves the product page (site/index.html) with the Buy buttons.
2. Receives "payment done" messages (webhooks) from the payment provider,
   creates a signed Pro license key and stores it.
3. Shows the buyer their key on the thank-you page.
4. Answers the bot's daily check: is this key still valid (not refunded),
   renew monthly keys, and allow at most MAX_MACHINES computers per key.

Only Python's standard library + `cryptography`. Settings come from
environment variables (see README.md in this folder). With
PAYMENT_PROVIDER=test (the default) no real money is involved: the Buy
button goes to a fake checkout so you can try the whole flow.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tradingbot.license import LicenseError, decode, sign  # noqa: E402

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
GRACE = 3 * 24 * 3600          # monthly keys stay valid 3 days past the paid date
MONTH = 31 * 24 * 3600


class Config:
    def __init__(self, env=None):
        e = os.environ if env is None else env
        self.private_key = e.get("LICENSE_PRIVATE_KEY", "")
        self.public_key = e.get("LICENSE_PUBLIC_KEY", "")  # empty = the one built into the bot
        self.provider = e.get("PAYMENT_PROVIDER", "test").lower()
        self.webhook_secret = e.get("WEBHOOK_SECRET", "")
        self.checkout = {"monthly": e.get("CHECKOUT_URL_MONTHLY", ""), "lifetime": e.get("CHECKOUT_URL_LIFETIME", "")}
        self.lifetime_variants = {x.strip() for x in e.get("LIFETIME_VARIANT_IDS", "").split(",") if x.strip()}
        self.price = {"monthly": e.get("PRICE_MONTHLY", "€19/month"), "lifetime": e.get("PRICE_LIFETIME", "€149 once")}
        self.admin_token = e.get("ADMIN_TOKEN", "")
        self.max_machines = int(e.get("MAX_MACHINES", "3"))
        self.db = e.get("DB_PATH", str(HERE / "licenses.db"))
        self.download_url = e.get("DOWNLOAD_URL", "")
        self.support_email = e.get("SUPPORT_EMAIL", "")


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS licenses(
            id TEXT PRIMARY KEY, key TEXT, email TEXT, plan TEXT, ref TEXT UNIQUE,
            provider TEXT, sub_id TEXT, payment_id TEXT, paid_until REAL DEFAULT 0,
            revoked INTEGER DEFAULT 0, created REAL);
        CREATE TABLE IF NOT EXISTS machines(
            license_id TEXT, machine TEXT, first_seen REAL, PRIMARY KEY(license_id, machine));
        CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, seen REAL);
        """)

    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows

    def seen_event(self, eid: str) -> bool:
        """True if this webhook was already handled (providers retry)."""
        if not eid:
            return False
        if self.q("SELECT 1 FROM events WHERE id=?", (eid,), one=True):
            return True
        self.q("INSERT INTO events VALUES(?,?)", (eid, time.time()))
        return False


class LicenseService:
    def __init__(self, cfg: Config, store: Store | None = None):
        self.cfg = cfg
        self.store = store or Store(cfg.db)

    # ------------------------------------------------------------ keys
    def _make_key(self, lid, email, plan, paid_until):
        if not self.cfg.private_key:
            raise RuntimeError("LICENSE_PRIVATE_KEY is not set on the server.")
        exp = 0 if plan == "lifetime" else int(paid_until + GRACE)
        return sign({"v": 1, "id": lid, "email": email, "plan": plan, "exp": exp, "iat": int(time.time())},
                    self.cfg.private_key)

    def issue(self, email, plan, ref=None, provider="manual", sub_id="", payment_id="", paid_until=None):
        """Create a license (or return the existing one for this ref)."""
        if ref:
            row = self.store.q("SELECT * FROM licenses WHERE ref=?", (ref,), one=True)
            if row:
                return dict(row)
        plan = "lifetime" if plan == "lifetime" else "monthly"
        lid = uuid.uuid4().hex[:16]
        paid_until = paid_until or (0 if plan == "lifetime" else time.time() + MONTH)
        key = self._make_key(lid, email, plan, paid_until)
        self.store.q("INSERT INTO licenses(id,key,email,plan,ref,provider,sub_id,payment_id,paid_until,created) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (lid, key, email, plan, ref or None, provider, sub_id, payment_id, paid_until, time.time()))
        return dict(self.store.q("SELECT * FROM licenses WHERE id=?", (lid,), one=True))

    def revoke(self, lid=None, sub_id=None, payment_id=None, revoked=True):
        for col, v in (("id", lid), ("sub_id", sub_id), ("payment_id", payment_id)):
            if v:
                self.store.q(f"UPDATE licenses SET revoked=? WHERE {col}=?", (int(revoked), v))

    def extend(self, sub_id, paid_until):
        """A subscription was paid again: move its paid date forward."""
        for row in self.store.q("SELECT * FROM licenses WHERE sub_id=?", (sub_id,)):
            pu = max(float(row["paid_until"] or 0), float(paid_until))
            key = self._make_key(row["id"], row["email"], row["plan"], pu)
            self.store.q("UPDATE licenses SET paid_until=?, key=?, revoked=0 WHERE id=?", (pu, key, row["id"]))

    def claim(self, ref):
        row = self.store.q("SELECT key, email, plan FROM licenses WHERE ref=? AND revoked=0", (ref,), one=True)
        return dict(row) if row else None

    # ------------------------------------------------------------ the bot asks
    def check(self, key, machine, renew=False) -> dict:
        try:
            info = decode(key, self.cfg.public_key or None,
                          now=0 if renew else None)  # expired keys may still be renewed
        except LicenseError as exc:
            return {"ok": False, "message": str(exc)}
        row = self.store.q("SELECT * FROM licenses WHERE id=?", (info.get("id"),), one=True)
        if row is None:
            return {"ok": True, "key": key}  # issued offline by hand: trust the signature
        if row["revoked"]:
            return {"ok": False, "revoked": True, "message": "This license was refunded or turned off. "
                                                            "Contact support if this is a mistake."}
        machine = str(machine)[:64]
        if machine:
            known = {r["machine"] for r in self.store.q("SELECT machine FROM machines WHERE license_id=?", (row["id"],))}
            if machine not in known:
                if len(known) >= self.cfg.max_machines:
                    return {"ok": False, "message": f"This key is already used on {len(known)} computers "
                                                    f"(the limit is {self.cfg.max_machines}). Contact support to move it."}
                self.store.q("INSERT INTO machines VALUES(?,?,?)", (row["id"], machine, time.time()))
        if row["plan"] != "lifetime" and row["paid_until"] + GRACE < time.time():
            return {"ok": False, "revoked": True, "message": "Your Pro subscription has ended. Renew it to keep "
                                                            "real-money trading."}
        return {"ok": True, "key": row["key"]}

    # ------------------------------------------------------------ webhooks
    def verify(self, provider, body: bytes, headers) -> bool:
        secret = self.cfg.webhook_secret.encode()
        if not secret:
            return False
        if provider == "lemonsqueezy":
            want = hmac.new(secret, body, hashlib.sha256).hexdigest()
            return hmac.compare_digest(want, headers.get("X-Signature", ""))
        if provider == "stripe":
            parts = dict(p.split("=", 1) for p in headers.get("Stripe-Signature", "").split(",") if "=" in p)
            sigs = [p.split("=", 1)[1] for p in headers.get("Stripe-Signature", "").split(",") if p.startswith("v1=")]
            t = parts.get("t", "0")
            if not t.isdigit() or abs(time.time() - int(t)) > 300:
                return False
            want = hmac.new(secret, f"{t}.".encode() + body, hashlib.sha256).hexdigest()
            return any(hmac.compare_digest(want, s) for s in sigs)
        return False

    def webhook(self, provider, ev: dict):
        if provider == "lemonsqueezy":
            return self._lemonsqueezy(ev)
        if provider == "stripe":
            return self._stripe(ev)
        raise ValueError("unknown provider")

    def _lemonsqueezy(self, ev):
        meta, data = ev.get("meta", {}), ev.get("data", {})
        name, a = meta.get("event_name", ""), data.get("attributes", {})
        ref = (meta.get("custom_data") or {}).get("ref")
        if self.store.seen_event(f"ls:{name}:{data.get('id')}:{a.get('updated_at', '')}"):
            return "duplicate"
        if name == "order_created" and a.get("status") == "paid":
            variant = str((a.get("first_order_item") or {}).get("variant_id", ""))
            if variant in self.cfg.lifetime_variants:
                self.issue(a.get("user_email", ""), "lifetime", ref, "lemonsqueezy", payment_id=str(data.get("id")))
                return "lifetime issued"
            return "ignored (subscription order: handled by subscription_created)"
        if name == "subscription_created":
            pu = _iso(a.get("renews_at")) or time.time() + MONTH
            self.issue(a.get("user_email", ""), "monthly", ref, "lemonsqueezy", sub_id=str(data.get("id")), paid_until=pu)
            return "monthly issued"
        if name in ("subscription_payment_success", "subscription_updated", "subscription_resumed"):
            sid = str(a.get("subscription_id") or data.get("id"))
            if a.get("status") in ("active", "on_trial", "paid", None) and a.get("renews_at"):
                self.extend(sid, _iso(a["renews_at"]))
            elif name == "subscription_payment_success":
                self.extend(sid, time.time() + MONTH)
            return "extended"
        if name in ("subscription_expired",):
            self.revoke(sub_id=str(data.get("id")))
            return "revoked"
        if name == "order_refunded":
            self.revoke(payment_id=str(data.get("id")))
            return "revoked"
        return "ignored"

    def _stripe(self, ev):
        if self.store.seen_event("st:" + str(ev.get("id", ""))):
            return "duplicate"
        t, o = ev.get("type", ""), (ev.get("data") or {}).get("object", {})
        if t == "checkout.session.completed" and o.get("payment_status") in ("paid", "no_payment_required"):
            email = (o.get("customer_details") or {}).get("email") or o.get("customer_email") or ""
            if o.get("mode") == "subscription":
                self.issue(email, "monthly", o.get("client_reference_id"), "stripe", sub_id=o.get("subscription") or "",
                           paid_until=time.time() + MONTH)
                return "monthly issued"
            self.issue(email, "lifetime", o.get("client_reference_id"), "stripe", payment_id=o.get("payment_intent") or "")
            return "lifetime issued"
        if t == "invoice.paid" and o.get("subscription"):
            ends = [ln.get("period", {}).get("end", 0) for ln in (o.get("lines") or {}).get("data", [])]
            self.extend(o["subscription"], max(ends + [time.time() + MONTH]))
            return "extended"
        if t == "customer.subscription.deleted":
            self.revoke(sub_id=o.get("id"))
            return "revoked"
        if t == "charge.refunded" and o.get("payment_intent"):
            self.revoke(payment_id=o["payment_intent"])
            return "revoked"
        return "ignored"


def _iso(s):
    if not s:
        return 0
    from datetime import datetime
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


# ------------------------------------------------------------------ web

def checkout_link(cfg: Config, plan: str, ref: str) -> str:
    if cfg.provider == "test":
        return "/test-checkout?" + urlencode({"plan": plan, "ref": ref})
    base = cfg.checkout.get(plan, "")
    if not base:
        return ""
    sep = "&" if "?" in base else "?"
    if cfg.provider == "lemonsqueezy":
        return base + sep + urlencode({"checkout[custom][ref]": ref})
    if cfg.provider == "stripe":  # Stripe Payment Links
        return base + sep + urlencode({"client_reference_id": ref})
    return base


def make_handler(svc: LicenseService):
    cfg = svc.cfg

    class H(BaseHTTPRequestHandler):
        server_version = "TBPro/1"

        def log_message(self, fmt, *a):
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else (
                json.dumps(body).encode() if ctype == "application/json" else body.encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _page(self, name):
            html = (SITE / name).read_text(encoding="utf-8")
            conf = {"provider": cfg.provider, "price": cfg.price, "download": cfg.download_url,
                    "support": cfg.support_email,
                    "ready": cfg.provider == "test" or all(cfg.checkout.values())}
            return html.replace("/*CONFIG*/{}", json.dumps(conf).replace("<", "\\u003c"))

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path in ("/", "/index.html"):
                return self._send(200, self._page("index.html"), "text/html")
            if u.path == "/thanks":
                return self._send(200, self._page("thanks.html"), "text/html")
            if u.path == "/healthz":
                return self._send(200, {"ok": True})
            if u.path == "/api/checkout":
                plan = "lifetime" if q.get("plan") == "lifetime" else "monthly"
                ref = q.get("ref", "")
                if len(ref) < 20:
                    return self._send(400, {"error": "bad ref"})
                link = checkout_link(cfg, plan, ref)
                return self._send(200, {"url": link} if link else {"error": "Payments are not set up yet."})
            if u.path == "/api/claim":
                c = svc.claim(q.get("ref", "")) if len(q.get("ref", "")) >= 20 else None
                return self._send(200, {"ok": True, **c} if c else {"ok": False, "pending": True})
            if u.path == "/test-checkout" and cfg.provider == "test":
                plan, ref = q.get("plan", "monthly"), q.get("ref", "")
                if len(ref) < 20:
                    return self._send(400, {"error": "bad ref"})
                svc.issue("test@example.com", plan, ref, "test")
                return self._send(302, b"", extra={"Location": "/thanks"})
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                return self._send(413, {"error": "too big"})
            raw = self.rfile.read(n) if n else b""
            try:
                if u.path.startswith("/webhook/"):
                    prov = u.path.rsplit("/", 1)[1]
                    if prov != cfg.provider or not svc.verify(prov, raw, self.headers):
                        return self._send(401, {"error": "bad signature"})
                    return self._send(200, {"ok": True, "result": svc.webhook(prov, json.loads(raw))})
                body = json.loads(raw or b"{}")
                if u.path == "/api/activate":
                    return self._send(200, svc.check(str(body.get("key", "")), body.get("machine", "")))
                if u.path == "/api/refresh":
                    return self._send(200, svc.check(str(body.get("key", "")), body.get("machine", ""), renew=True))
                if u.path.startswith("/api/admin/"):
                    if not cfg.admin_token or not hmac.compare_digest(self.headers.get("X-Admin-Token", ""), cfg.admin_token):
                        return self._send(403, {"error": "forbidden"})
                    if u.path == "/api/admin/issue":
                        row = svc.issue(str(body.get("email", "")), str(body.get("plan", "lifetime")))
                        return self._send(200, {"ok": True, "key": row["key"], "id": row["id"]})
                    if u.path == "/api/admin/revoke":
                        svc.revoke(lid=str(body.get("id", "")), revoked=not body.get("undo"))
                        return self._send(200, {"ok": True})
            except (ValueError, KeyError) as exc:
                return self._send(400, {"error": str(exc)})
            return self._send(404, {"error": "not found"})

    return H


def serve(cfg: Config | None = None, port: int | None = None):
    cfg = cfg or Config()
    if cfg.provider != "test" and not cfg.webhook_secret:
        print("WARNING: WEBHOOK_SECRET is not set, so payments can't be confirmed.")
    svc = LicenseService(cfg)
    port = port or int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(svc))
    print(f"License server on http://localhost:{port}  (payments: {cfg.provider})")
    srv.serve_forever()

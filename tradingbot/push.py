"""Phone notifications (Web Push) for the home-screen app on iPhone and for desktop browsers.

No third-party push service account is needed: the bot signs its own messages (VAPID) and
encrypts them for each device (RFC 8291, aes128gcm), then hands them to the browser's push
service (Apple, Google, Mozilla). Subscriptions and keys live in push.json on this computer.
"""
from __future__ import annotations

import base64
import json
import os
import struct
import threading
import time
import re
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hmac import HMAC

FILE = Path(__file__).resolve().parent.parent / "push.json"
CONTACT = "https://github.com/ntaxyt/trading-bot"
_lock = threading.Lock()


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(d: dict):
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(FILE)
    try:
        FILE.chmod(0o600)
    except OSError:
        pass


def _vapid_key() -> ec.EllipticCurvePrivateKey:
    with _lock:
        d = load()
        if not d.get("vapid"):
            k = ec.generate_private_key(ec.SECP256R1())
            d["vapid"] = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()).decode()
            save(d)
        return serialization.load_pem_private_key(d["vapid"].encode(), None)


def _raw_pub(k) -> bytes:
    return k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def public_key() -> str:
    """For pushManager.subscribe(applicationServerKey)."""
    return b64u(_raw_pub(_vapid_key()))


# ----------------------------------------------------------------- subscriptions
def subscribe(sub: dict, device: str = "") -> int:
    ep = str(sub.get("endpoint", ""))
    keys = sub.get("keys") or {}
    if not ep.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("That browser didn't give a valid notification subscription.")
    with _lock:
        d = load()
        subs = [s for s in d.get("subs", []) if s["endpoint"] != ep]
        subs.append({"endpoint": ep, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
                     "device": device[:40], "added": int(time.time())})
        d["subs"] = subs[-10:]
        save(d)
        return len(d["subs"])


def unsubscribe(endpoint: str | None = None):
    with _lock:
        d = load()
        d["subs"] = [s for s in d.get("subs", []) if endpoint and s["endpoint"] != endpoint]
        save(d)


def devices() -> list[dict]:
    return [{"device": s.get("device") or "device", "added": s.get("added")} for s in load().get("subs", [])]


def enabled() -> bool:
    return load().get("on", True) and bool(load().get("subs"))


# ----------------------------------------------------------------- crypto (RFC 8291 / 8188)
def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    h = HMAC(salt, hashes.SHA256())
    h.update(ikm)
    return h.finalize()


def _hkdf_expand(prk: bytes, info: bytes, n: int) -> bytes:
    h = HMAC(prk, hashes.SHA256())
    h.update(info + b"\x01")
    return h.finalize()[:n]


def encrypt(payload: bytes, p256dh: str, auth: str, *, _as_key=None, _salt=None) -> bytes:
    ua_pub = unb64u(p256dh)
    auth_secret = unb64u(auth)
    as_key = _as_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = _raw_pub(as_key)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = _hkdf_expand(_hkdf_extract(auth_secret, shared), b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = _salt or os.urandom(16)
    prk = _hkdf_extract(salt, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub + body


def _jwt(aud: str) -> str:
    k = _vapid_key()
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": aud, "exp": int(time.time()) + 12 * 3600, "sub": CONTACT},
                             separators=(",", ":")).encode())
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    der = k.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return f"{head}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def _post(sub: dict, data: bytes, ttl=3600) -> int:
    from . import net
    u = urlparse(sub["endpoint"])
    req = urllib.request.Request(sub["endpoint"], data=encrypt(data, sub["keys"]["p256dh"], sub["keys"]["auth"]),
                                 method="POST", headers={
                                     "Authorization": f"vapid t={_jwt(f'{u.scheme}://{u.netloc}')}, k={public_key()}",
                                     "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                                     "TTL": str(ttl), "Urgency": "normal"})
    try:
        with urllib.request.urlopen(req, timeout=15, context=net._CTX) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def send(title: str, body: str, url: str = "/", tag: str | None = None) -> dict:
    """Send to every saved device. Dead subscriptions (404/410) are removed."""
    d = load()
    if not d.get("on", True):
        return {"sent": 0, "failed": 0}
    msg = json.dumps({"title": title[:80], "body": body[:300], "url": url, "tag": tag}).encode()
    sent = failed = 0
    dead = []
    for s in d.get("subs", []):
        try:
            code = _post(s, msg)
        except Exception:  # noqa: BLE001
            code = 0
        if 200 <= code < 300:
            sent += 1
        else:
            failed += 1
            if code in (404, 410):
                dead.append(s["endpoint"])
    if dead:
        with _lock:
            d2 = load()
            d2["subs"] = [s for s in d2.get("subs", []) if s["endpoint"] not in dead]
            save(d2)
    return {"sent": sent, "failed": failed}


def send_bg(title: str, body: str, url: str = "/"):
    if load().get("subs"):
        threading.Thread(target=send, args=(title, body, url), daemon=True).start()


class Fanout:
    """Wraps the Telegram sender so every alert also goes to the phone as a notification."""
    def __init__(self, tg):
        self.tg = tg

    QUIET = re.compile(r"^(Couldn't update prices|Prices are loading|Live check failed|Your chat id)")

    def send(self, text, *a, **k):
        try:
            if not self.QUIET.match(str(text)):
                send_bg("Trading Bot", str(text))
        except Exception:  # noqa: BLE001
            pass
        return self.tg.send(text, *a, **k)

    def __getattr__(self, name):
        return getattr(self.tg, name)

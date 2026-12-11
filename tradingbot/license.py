"""Pro license: the free version does paper trading and Bybit testnet
(practice money). Trading with REAL money needs a paid Pro license key.

How a key works
* A key looks like  TBPRO-<data>.<signature> . The data says who bought it,
  which plan, and until when it is valid (0 = forever).
* The signature is made with a private key that only the license server
  has. The bot checks it with the matching PUBLIC key below, so nobody can
  make up a key or change the expiry date, even offline.
* If a license server is set, the bot also checks in with it when you enter
  a key and about once a day (refunded/revoked keys stop working, monthly
  keys get renewed automatically, and one key works on at most a few
  computers). If the server can't be reached the bot keeps working on the
  signed key alone, so an internet outage never stops your trading.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LICENSE_FILE = ROOT / "license.json"
PREFIX = "TBPRO-"
# The license server's public key (safe to publish). Its private half stays
# on the server. Change both together if the private key ever leaks.
PUBLIC_KEY_B64 = "GSKsJGAoFzYpKRpmM1TluQKiMbEi3IoTWztblv92IPg="
# Where the license server / product page lives once it's online. Empty =
# offline checks only. Can be overridden with TB_LICENSE_SERVER.
LICENSE_SERVER = os.environ.get("TB_LICENSE_SERVER", "").rstrip("/")
CHECK_EVERY = 24 * 3600
RENEW_BEFORE = 4 * 24 * 3600


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def machine_id() -> str:
    """An anonymous id for this computer (a hash, no personal data)."""
    raw = f"{uuid.getnode()}|{platform.node()}|{platform.system()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


class LicenseError(ValueError):
    pass


def decode(key: str, public_key_b64: str | None = None, now: float | None = None) -> dict:
    """Check a key's signature and expiry. Returns its data or raises
    LicenseError with a plain-English reason."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    key = "".join(str(key).split())
    if not key.startswith(PREFIX) or key.count(".") != 1:
        raise LicenseError("That doesn't look like a license key. It starts with TBPRO-")
    data, sig = key[len(PREFIX):].split(".")
    try:
        pub = Ed25519PublicKey.from_public_bytes(_b64d(public_key_b64 or PUBLIC_KEY_B64))
        pub.verify(_b64d(sig), data.encode())
        info = json.loads(_b64d(data))
    except (InvalidSignature, ValueError, TypeError):
        raise LicenseError("This license key is not valid. Copy it again from your purchase email.")
    exp = float(info.get("exp") or 0)
    if exp and (time.time() if now is None else now) > exp:
        raise LicenseError("This license has expired. Renew it to keep trading with real money.")
    return info


def sign(info: dict, private_key_b64: str) -> str:
    """Make a key (used by the license server and the tests)."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    data = _b64e(json.dumps(info, separators=(",", ":"), sort_keys=True).encode())
    sig = Ed25519PrivateKey.from_private_bytes(_b64d(private_key_b64)).sign(data.encode())
    return PREFIX + data + "." + _b64e(sig)


def _post(path: str, body: dict, server: str, timeout=8) -> dict:
    req = urllib.request.Request(server + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


class License:
    def __init__(self, path: Path = LICENSE_FILE, public_key_b64: str | None = None,
                 server: str | None = None, post=_post):
        self.path = path
        self.pub = public_key_b64
        self.server = LICENSE_SERVER if server is None else server
        self.post = post

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save(self, d: dict):
        self.path.write_text(json.dumps(d, indent=1), encoding="utf-8")

    # ------------------------------------------------------------ questions
    def info(self) -> dict | None:
        """The current valid license, or None."""
        d = self._load()
        if not d.get("key") or d.get("revoked"):
            return None
        try:
            return decode(d["key"], self.pub)
        except LicenseError:
            return None

    def is_pro(self) -> bool:
        return self.info() is not None

    def status(self) -> dict:
        d, info = self._load(), self.info()
        out = {"pro": info is not None, "buy_url": (self.server + "/#pricing") if self.server else ""}
        if info:
            out.update(plan=info.get("plan"), email=info.get("email", ""), expires=info.get("exp") or 0)
        elif d.get("key"):
            try:
                decode(d["key"], self.pub)
                out["problem"] = d.get("message") or "This license was turned off by the server."
            except LicenseError as exc:
                out["problem"] = str(exc)
        return out

    # ------------------------------------------------------------ actions
    def activate(self, key: str) -> str:
        key = "".join(str(key).split())
        info = decode(key, self.pub)
        if self.server:
            try:
                r = self.post("/api/activate", {"key": key, "machine": machine_id()}, self.server)
            except Exception:
                r = None  # offline: the signed key is enough
            if r is not None and not r.get("ok"):
                raise LicenseError(r.get("message") or "The license server refused this key.")
            if r and r.get("key"):
                key, info = r["key"], decode(r["key"], self.pub)
        self._save({"key": key, "checked": time.time()})
        return f"Pro unlocked{' for ' + info['email'] if info.get('email') else ''}. Real-money trading is available."

    def remove(self) -> str:
        self.path.unlink(missing_ok=True)
        return "License removed from this computer."

    def check_in(self, force=False):
        """Daily check with the server: renew monthly keys, apply revocations.
        Never locks you out just because the server is unreachable."""
        d = self._load()
        if not self.server or not d.get("key"):
            return
        try:
            info = decode(d["key"], self.pub)
            soon = info.get("exp") and info["exp"] - time.time() < RENEW_BEFORE
        except LicenseError:
            soon = True  # expired: ask for a renewed key
        if not force and not soon and time.time() - d.get("checked", 0) < CHECK_EVERY:
            return
        try:
            r = self.post("/api/refresh", {"key": d["key"], "machine": machine_id()}, self.server)
        except Exception:
            return
        d["checked"] = time.time()
        if r.get("ok") and r.get("key"):
            try:
                decode(r["key"], self.pub)
                d["key"] = r["key"]
                d.pop("revoked", None)
            except LicenseError:
                pass
        elif r.get("revoked"):
            d["revoked"] = True
            d["message"] = r.get("message", "")
        self._save(d)


def is_pro() -> bool:
    return License().is_pro()


NEEDS_PRO = ("Real-money trading is a Pro feature. Paper trading and Bybit testnet (practice money) "
             "are free. Unlock Pro in the dashboard: Settings > Pro.")

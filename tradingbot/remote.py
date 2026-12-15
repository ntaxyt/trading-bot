"""Phone access from anywhere, privately, through Tailscale.

How it works
------------
* Tailscale is a free private network between your own devices. Nothing is
  opened to the public internet.
* When you turn on Phone access, the bot asks Tailscale to serve the dashboard
  at https://<your-mac>.<your-tailnet>.ts.net (Tailscale Serve). Only devices
  signed in to your Tailscale account can open that address.
* Tailscale adds a `Tailscale-User-Login` header to those requests, so the bot
  knows a request came from your phone and not from this computer.
* On the phone, switching to real money needs Face ID (a passkey stored on
  your iPhone) or your phone PIN, as well as typing YES.
* API keys, Telegram and the phone settings themselves can only be changed on
  the computer.

Everything is stored in remote.json next to the bot (never uploaded).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import os
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "remote.json"
PORT_DEFAULT = 8765
_lock = threading.Lock()
_challenges: dict[str, float] = {}
_fails: list[float] = []

# Changing these needs the computer: they are about access itself.
COMPUTER_ONLY = {"/api/keys", "/api/telegram", "/api/remote", "/api/quit"}
# These need Face ID or the PIN when they come from the phone.
NEEDS_FACE_ID = {"/api/live", "/api/paper_reset", "/api/update"}


# ---------------------------------------------------------------- storage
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
        os.chmod(FILE, 0o600)
    except OSError:
        pass


def enabled() -> bool:
    return bool(load().get("enabled"))


def is_phone_request(headers) -> bool:
    """True when the request came in through Tailscale Serve (i.e. from another device)."""
    host = (headers.get("Host") or "").split(":")[0].lower()
    return bool(headers.get("Tailscale-User-Login")) or host.endswith(".ts.net")


def host_allowed(host: str) -> bool:
    host = host.split(":")[0].lower()
    if host in ("127.0.0.1", "localhost"):
        return True
    d = load()
    return bool(d.get("enabled")) and host.endswith(".ts.net") and host == (d.get("hostname") or "").lower()


# ---------------------------------------------------------------- Tailscale CLI
def tailscale_cli() -> str | None:
    for c in ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
              "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale",
              r"C:\Program Files\Tailscale\tailscale.exe"):
        p = shutil.which(c) or (c if os.path.isfile(c) else None)
        if p:
            return p
    return None


def _run(args, timeout=20):
    """Run the Tailscale CLI. Never hangs: on timeout returns code -9 plus whatever it printed
    (Tailscale sometimes waits for you to approve something in the browser)."""
    cli = tailscale_cli()
    if not cli:
        raise RuntimeError("Tailscale isn't installed on this computer yet.")
    try:
        r = subprocess.run([cli, *args], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        def _s(x):
            return x.decode(errors="replace") if isinstance(x, bytes) else (x or "")
        return -9, _s(exc.stdout) + _s(exc.stderr)
    except OSError as exc:
        raise RuntimeError(f"Couldn't start Tailscale: {exc}") from None
    return r.returncode, (r.stdout or "") + (r.stderr or "")


_URL = re.compile(r"https://login\.tailscale\.com/\S+")


def approval_link(text: str) -> str:
    m = _URL.search(text or "")
    return m.group(0).rstrip(".,)") if m else ""


def tailscale_state() -> dict:
    """{installed, running, hostname, login, error}"""
    out = {"installed": bool(tailscale_cli()), "running": False, "hostname": "", "login": "", "error": ""}
    if not out["installed"]:
        out["error"] = "Tailscale isn't installed on this computer yet."
        return out
    try:
        code, text = _run(["status", "--json"])
        st = json.loads(text[text.index("{"):]) if "{" in text else {}
        out["running"] = st.get("BackendState") == "Running"
        out["hostname"] = (st.get("Self") or {}).get("DNSName", "").rstrip(".")
        uid = str((st.get("Self") or {}).get("UserID", ""))
        out["login"] = ((st.get("User") or {}).get(uid) or {}).get("LoginName", "")
        if not out["running"]:
            out["error"] = "Tailscale is installed but not signed in. Open Tailscale and sign in."
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"Couldn't talk to Tailscale: {str(exc)[:120]}"
    return out


class NeedsApproval(RuntimeError):
    """Tailscale wants a one-time OK in the browser (Serve / HTTPS not enabled yet)."""
    def __init__(self, msg, link):
        super().__init__(msg)
        self.link = link


def start_serve(port=PORT_DEFAULT) -> str:
    code, text = _run(["serve", "--bg", "--yes", "--https=443", f"http://127.0.0.1:{port}"], timeout=15)
    if code != 0 and ("not defined" in text.lower() or "unknown flag" in text.lower()):
        code, text = _run(["serve", "--bg", "--https=443", f"http://127.0.0.1:{port}"], timeout=15)
    if code == 0:
        return text
    link = approval_link(text)
    low = text.lower()
    if link or code == -9 or ("https" in low and "enable" in low):
        link = link or "https://login.tailscale.com/admin/dns"
        raise NeedsApproval("One more step: Tailscale needs a one-time OK to share the dashboard with your phone. "
                            "A page opens (or open the link below): press Enable, then press Turn on phone access again.",
                            link)
    if "access denied" in low or "permission" in low:
        raise RuntimeError("Tailscale refused: it needs permission. Open the Tailscale app, make sure it says "
                           f"Connected, then try again. (Tailscale said: {text.strip()[:160]})")
    raise RuntimeError(f"Tailscale couldn't share the dashboard. Tailscale said: {text.strip()[:240] or 'nothing'}")


def serving(port=PORT_DEFAULT) -> bool:
    """Is Tailscale still sharing the dashboard with your phone?"""
    try:
        code, text = _run(["serve", "status"], timeout=15)
    except Exception:  # noqa: BLE001
        return False
    return code == 0 and (f"127.0.0.1:{port}" in text or f"localhost:{port}" in text)


def stop_serve(port=PORT_DEFAULT):
    try:
        _run(["serve", "--https=443", f"http://127.0.0.1:{port}", "off"])
    except Exception:  # noqa: BLE001
        pass


def enable(port=PORT_DEFAULT) -> dict:
    st = tailscale_state()
    if not st["installed"]:
        raise ValueError("Tailscale isn't installed on this computer yet. Get it from tailscale.com/download, "
                         "sign in, then press Turn on phone access again.")
    if not st["running"]:
        raise ValueError(st["error"] or "Tailscale isn't connected. Open the Tailscale app and sign in.")
    if not st["hostname"]:
        raise ValueError("Tailscale is on but has no name for this computer yet. Wait a few seconds and try again.")
    start_serve(port)   # raises NeedsApproval / RuntimeError with a plain-English reason
    d = load()
    d.update(enabled=True, hostname=st["hostname"], login=st["login"])
    save(d)
    return d


def disable(port=PORT_DEFAULT):
    stop_serve(port)
    d = load()
    d["enabled"] = False
    save(d)


def url() -> str:
    h = load().get("hostname")
    return f"https://{h}/" if h else ""


def qr_svg(text: str) -> str:
    try:
        import segno
    except ImportError:
        return ""
    import io
    buf = io.BytesIO()
    q = segno.make_qr(text, error="m")   # always a normal QR (iPhone cameras can't read Micro QR)
    q.save(buf, kind="svg", scale=1, border=2, dark="#111", light="#fff", xmldecl=False, svgns=True)
    svg = buf.getvalue().decode()
    # Scale to whatever box it's shown in (without a viewBox the code got cut off on the right and bottom).
    n = q.symbol_size(scale=1, border=2)[0]
    svg = re.sub(r'<svg([^>]*?) width="\d+" height="\d+"', rf'<svg\1 viewBox="0 0 {n} {n}" shape-rendering="crispEdges"', svg, count=1)
    return svg


def status() -> dict:
    d = load()
    return {"enabled": bool(d.get("enabled")), "url": url() if d.get("enabled") else "",
            "hostname": d.get("hostname", ""), "pin_set": bool(d.get("pin_hash")),
            "face_id": len(d.get("passkeys") or []), "tailscale_installed": bool(tailscale_cli())}


# ---------------------------------------------------------------- PIN
def set_pin(pin: str):
    pin = str(pin or "").strip()
    if not (pin.isdigit() and 4 <= len(pin) <= 8):
        raise ValueError("The PIN must be 4 to 8 digits.")
    salt = secrets.token_bytes(16)
    d = load()
    d["pin_salt"] = salt.hex()
    d["pin_hash"] = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 200_000).hex()
    save(d)


def _locked() -> bool:
    now = time.time()
    _fails[:] = [t for t in _fails if now - t < 900]
    return len(_fails) >= 5


def check_pin(pin: str) -> bool:
    d = load()
    if not d.get("pin_hash") or _locked():
        return False
    h = hashlib.pbkdf2_hmac("sha256", str(pin or "").encode(), bytes.fromhex(d["pin_salt"]), 200_000).hex()
    ok = hmac.compare_digest(h, d["pin_hash"])
    if not ok:
        _fails.append(time.time())
    return ok


# ---------------------------------------------------------------- Face ID (WebAuthn passkey)
def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    s = str(s or "")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_challenge() -> str:
    c = b64u(secrets.token_bytes(32))
    now = time.time()
    with _lock:
        for k in [k for k, t in _challenges.items() if now - t > 120]:
            del _challenges[k]
        _challenges[c] = now
    return c


def _use_challenge(c: str) -> bool:
    with _lock:
        t = _challenges.pop(c, None)
    return t is not None and time.time() - t <= 120


def _cbor(b: bytes, i=0):
    """Just enough CBOR to read a WebAuthn attestation object."""
    ib = b[i]; i += 1
    major, info = ib >> 5, ib & 31
    if info < 24:
        val = info
    elif info == 24:
        val = b[i]; i += 1
    elif info == 25:
        val = struct.unpack(">H", b[i:i + 2])[0]; i += 2
    elif info == 26:
        val = struct.unpack(">I", b[i:i + 4])[0]; i += 4
    elif info == 27:
        val = struct.unpack(">Q", b[i:i + 8])[0]; i += 8
    else:
        raise ValueError("unsupported CBOR")
    if major == 0:
        return val, i
    if major == 1:
        return -1 - val, i
    if major == 2:
        return b[i:i + val], i + val
    if major == 3:
        return b[i:i + val].decode(), i + val
    if major == 4:
        out = []
        for _ in range(val):
            x, i = _cbor(b, i); out.append(x)
        return out, i
    if major == 5:
        out = {}
        for _ in range(val):
            k, i = _cbor(b, i); v, i = _cbor(b, i); out[k] = v
        return out, i
    if major == 7:
        return {20: False, 21: True, 22: None}.get(info), i
    raise ValueError("unsupported CBOR")


def _cose_to_pem(cose: dict) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    if cose.get(3) != -7 or cose.get(1) != 2 or cose.get(-1) != 1:
        raise ValueError("Only Face ID / Touch ID passkeys (ES256) are supported.")
    x, y = cose[-2], cose[-3]
    pub = ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()).public_key()
    return pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def _check_client(client_json: bytes, kind: str, origin: str) -> dict:
    cd = json.loads(client_json)
    if cd.get("type") != kind:
        raise ValueError("Face ID check failed (wrong type).")
    if not _use_challenge(cd.get("challenge", "")):
        raise ValueError("Face ID check expired. Try again.")
    if cd.get("origin") != origin:
        raise ValueError("Face ID check failed (wrong address).")
    return cd


def register_passkey(body: dict, origin: str, rp_id: str, device="iPhone"):
    client = unb64u(body.get("clientDataJSON"))
    _check_client(client, "webauthn.create", origin)
    att, _ = _cbor(unb64u(body.get("attestationObject")))
    ad = att["authData"]
    if ad[:32] != hashlib.sha256(rp_id.encode()).digest():
        raise ValueError("Face ID setup failed (wrong address).")
    flags = ad[32]
    if not flags & 0x40:
        raise ValueError("Face ID setup failed (no key).")
    cred_len = struct.unpack(">H", ad[53:55])[0]
    cred_id = ad[55:55 + cred_len]
    cose, _ = _cbor(ad, 55 + cred_len)
    pem = _cose_to_pem(cose)
    d = load()
    keys = [k for k in d.get("passkeys") or [] if k["id"] != b64u(cred_id)]
    keys.append({"id": b64u(cred_id), "pem": pem, "rp": rp_id, "device": str(device)[:40],
                 "added": time.strftime("%Y-%m-%d %H:%M")})
    d["passkeys"] = keys[-5:]
    save(d)


def verify_passkey(body: dict, origin: str, rp_id: str) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = next((k for k in load().get("passkeys") or [] if k["id"] == body.get("id")), None)
    if not key or key.get("rp") != rp_id:
        raise ValueError("This phone's Face ID isn't set up for the bot yet.")
    client = unb64u(body.get("clientDataJSON"))
    _check_client(client, "webauthn.get", origin)
    ad = unb64u(body.get("authenticatorData"))
    if ad[:32] != hashlib.sha256(rp_id.encode()).digest():
        raise ValueError("Face ID check failed (wrong address).")
    if (ad[32] & 0x05) != 0x05:  # user present + user verified (Face ID)
        raise ValueError("Face ID wasn't confirmed.")
    pub = serialization.load_pem_public_key(key["pem"].encode())
    try:
        pub.verify(unb64u(body.get("signature")), ad + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise ValueError("Face ID check failed.") from None
    return True


def authorize(body: dict, headers) -> None:
    """Raise ValueError unless a phone request carries a valid Face ID or PIN check."""
    auth = body.get("auth") or {}
    host = (headers.get("Host") or "").split(":")[0].lower()
    if auth.get("pin"):
        if _locked():
            raise ValueError("Too many wrong PINs. Try again in 15 minutes.")
        if not check_pin(auth["pin"]):
            raise ValueError("Wrong PIN.")
        return
    if auth.get("id"):
        verify_passkey(auth, f"https://{host}", host)
        return
    raise ValueError("Confirm with Face ID or your PIN to do this from your phone.")


if __name__ == "__main__":  # quick manual check: python -m tradingbot.remote
    print(json.dumps(tailscale_state(), indent=1), file=sys.stderr)

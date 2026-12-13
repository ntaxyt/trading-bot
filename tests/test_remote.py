import hashlib
import json
import struct
import threading
import types
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from tradingbot import app as A
from tradingbot import remote as R

HOST = "macbook.tail1234.ts.net"


@pytest.fixture(autouse=True)
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "FILE", tmp_path / "remote.json")
    R._fails.clear()


def _cbor_bytes(b):
    return bytes([0x58, len(b)]) + b if len(b) < 256 else bytes([0x59]) + struct.pack(">H", len(b)) + b


def _make_passkey(origin, rp):
    key = ec.generate_private_key(ec.SECP256R1())
    nums = key.public_key().public_numbers()
    x, y = nums.x.to_bytes(32, "big"), nums.y.to_bytes(32, "big")
    # COSE key {1:2, 3:-7, -1:1, -2:x, -3:y}
    cose = bytes([0xA5, 0x01, 0x02, 0x03, 0x26, 0x20, 0x01, 0x21]) + _cbor_bytes(x) + bytes([0x22]) + _cbor_bytes(y)
    cred = b"credential-id-123"
    ad = hashlib.sha256(rp.encode()).digest() + bytes([0x45]) + b"\0\0\0\0" + b"\0" * 16 + struct.pack(">H", len(cred)) + cred + cose
    att = bytes([0xA3, 0x63]) + b"fmt" + bytes([0x64]) + b"none" + bytes([0x67]) + b"attStmt" + bytes([0xA0]) + bytes([0x68]) + b"authData" + _cbor_bytes(ad)
    ch = R.new_challenge()
    client = json.dumps({"type": "webauthn.create", "challenge": ch, "origin": origin}).encode()
    R.register_passkey({"clientDataJSON": R.b64u(client), "attestationObject": R.b64u(att)}, origin, rp)
    return key, R.b64u(cred)


def _assertion(key, cred_id, origin, rp, flags=0x05):
    ch = R.new_challenge()
    client = json.dumps({"type": "webauthn.get", "challenge": ch, "origin": origin}).encode()
    ad = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + b"\0\0\0\1"
    sig = key.sign(ad + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
    return {"id": cred_id, "clientDataJSON": R.b64u(client), "authenticatorData": R.b64u(ad), "signature": R.b64u(sig)}


def test_pin_and_lockout():
    with pytest.raises(ValueError):
        R.set_pin("12a4")
    R.set_pin("4821")
    assert R.check_pin("4821") and not R.check_pin("0000")
    for _ in range(5):
        R.check_pin("0000")
    assert not R.check_pin("4821")  # locked for 15 minutes


def test_face_id_passkey_roundtrip():
    origin = f"https://{HOST}"
    key, cid = _make_passkey(origin, HOST)
    assert R.verify_passkey(_assertion(key, cid, origin, HOST), origin, HOST)
    with pytest.raises(ValueError):  # Face ID not confirmed (no UV flag)
        R.verify_passkey(_assertion(key, cid, origin, HOST, flags=0x01), origin, HOST)
    with pytest.raises(ValueError):  # another site
        R.verify_passkey(_assertion(key, cid, "https://evil.ts.net", HOST), origin, HOST)
    other = ec.generate_private_key(ec.SECP256R1())
    with pytest.raises(ValueError):  # wrong key
        R.verify_passkey(_assertion(other, cid, origin, HOST), origin, HOST)
    a = _assertion(key, cid, origin, HOST)
    R.verify_passkey(a, origin, HOST)
    with pytest.raises(ValueError):  # challenge can't be replayed
        R.verify_passkey(a, origin, HOST)


@pytest.fixture
def server():
    calls = []
    fake = types.SimpleNamespace(live_switch=lambda on, ok, close=False: calls.append((on, ok)) or "switched")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), A.make_handler(fake, "tok"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], calls
    srv.shutdown()


def _req(port, path, body=None, phone=False, host=None):
    h = {"X-Token": "tok", "Content-Type": "application/json"}
    if phone:
        h.update({"Host": HOST, "Tailscale-User-Login": "nick@example.com"})
    elif host:
        h["Host"] = host
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=h)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_phone_blocked_until_enabled(server):
    port, _ = server
    assert _req(port, "/", phone=True)[0] == 403
    assert _req(port, "/", host="evil.example.com")[0] == 403
    code, html = _req(port, "/")
    assert code == 200 and b'"__PHONE__"' not in html and b'PHONE=""==="1"' in html


def test_phone_rules(server):
    port, calls = server
    R.save({"enabled": True, "hostname": HOST, "login": "nick@example.com"})
    code, html = _req(port, "/", phone=True)
    assert code == 200 and b'PHONE="1"==="1"' in html
    assert _req(port, "/icon-180.png", phone=True)[0] == 200
    assert _req(port, "/api/remote", phone=True)[0] == 403
    r = json.loads(_req(port, "/api/keys", {"key": "a", "secret": "b"}, phone=True)[1])
    assert not r["ok"] and "computer" in r["message"]
    r = json.loads(_req(port, "/api/live", {"on": True, "confirm": "YES"}, phone=True)[1])
    assert not r["ok"] and "Face ID" in r["message"] and not calls
    R.set_pin("4821")
    r = json.loads(_req(port, "/api/live", {"on": True, "confirm": "YES", "auth": {"pin": "1111"}}, phone=True)[1])
    assert not r["ok"] and not calls
    r = json.loads(_req(port, "/api/live", {"on": True, "confirm": "YES", "auth": {"pin": "4821"}}, phone=True)[1])
    assert r["ok"] and calls == [(True, True)]
    # switching back to paper never needs Face ID
    assert json.loads(_req(port, "/api/live", {"on": False}, phone=True)[1])["ok"]
    # same computer: no Face ID needed (YES confirm still applies)
    assert json.loads(_req(port, "/api/live", {"on": True, "confirm": "YES"})[1])["ok"]


def test_other_tailscale_user_rejected(server):
    port, _ = server
    R.save({"enabled": True, "hostname": HOST, "login": "someone-else@example.com"})
    assert _req(port, "/", phone=True)[0] == 403


def test_qr_svg_scales_to_its_box():
    from tradingbot import remote as R
    svg = R.qr_svg("https://nikolaoss-macbook-pro.tail783ce6.ts.net/")
    head = svg[:svg.index(">")]
    assert 'viewBox="0 0 37 37"' in head and "width=" not in head

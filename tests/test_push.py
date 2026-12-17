import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tradingbot import push as P


def _decrypt(body: bytes, ua_key, auth: bytes) -> bytes:
    """What the phone's browser does (RFC 8291), to prove our encryption is right."""
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_pub = body[21:21 + idlen]
    ct = body[21 + idlen:]
    ua_pub = ua_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = P._hkdf_expand(P._hkdf_extract(auth, shared), b"WebPush: info\x00" + ua_pub + as_pub, 32)
    prk = P._hkdf_extract(salt, ikm)
    cek = P._hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = P._hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    assert rs == 4096
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    assert pt.endswith(b"\x02")
    return pt[:-1]


def test_roundtrip():
    ua = ec.generate_private_key(ec.SECP256R1())
    pub = ua.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    msg = json.dumps({"title": "Trading Bot", "body": "Bought BTC"}).encode()
    body = P.encrypt(msg, P.b64u(pub), P.b64u(auth))
    assert _decrypt(body, ua, auth) == msg


def test_vapid_and_subscriptions(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "FILE", tmp_path / "push.json")
    key = P.public_key()
    assert len(P.unb64u(key)) == 65 and P.public_key() == key  # stable
    jwt = P._jwt("https://web.push.apple.com")
    head, claims, sig = jwt.split(".")
    assert json.loads(P.unb64u(claims))["aud"] == "https://web.push.apple.com" and len(P.unb64u(sig)) == 64
    sub = {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": key, "auth": P.b64u(b"x" * 16)}}
    assert P.subscribe(sub, "iPhone") == 1 and P.subscribe(sub, "iPhone") == 1
    sent = []
    monkeypatch.setattr(P, "_post", lambda s, data, ttl=3600: sent.append(s["endpoint"]) or 410)
    r = P.send("t", "b")
    assert r == {"sent": 0, "failed": 1} and P.load()["subs"] == []  # gone (410) -> removed

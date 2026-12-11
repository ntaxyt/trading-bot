"""python -m license_server serve | keygen | issue EMAIL [lifetime|monthly]"""
import base64
import sys

from .server import Config, LicenseService, serve


def main(argv):
    cmd = argv[0] if argv else "serve"
    if cmd == "serve":
        serve()
    elif cmd == "keygen":
        from cryptography.hazmat.primitives import serialization as s
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        k = Ed25519PrivateKey.generate()
        b = lambda x: base64.urlsafe_b64encode(x).decode()
        print("LICENSE_PRIVATE_KEY=" + b(k.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())))
        print("PUBLIC_KEY_B64 (put in tradingbot/license.py) = " +
              b(k.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)))
    elif cmd == "issue":
        email, plan = argv[1], (argv[2] if len(argv) > 2 else "lifetime")
        print(LicenseService(Config()).issue(email, plan)["key"])
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

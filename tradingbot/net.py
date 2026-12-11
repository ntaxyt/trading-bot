"""Internet helper used for every download.

Python from python.org on a Mac ships WITHOUT the list of trusted website
certificates, so plain urllib fails with "certificate verify failed" on every
HTTPS site. We always use the `certifi` certificate list (installed with the
bot's other tools), which works the same on Mac, Windows and Linux.
"""
from __future__ import annotations

import gzip
import json
import ssl
import urllib.error
import urllib.request

try:
    import certifi
    _CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:  # certifi missing: fall back to the system's certificates
    _CTX = ssl.create_default_context()

USER_AGENT = "Mozilla/5.0 (compatible; trading-bot/1.0)"


def fetch(url: str, data: bytes | None = None, headers: dict | None = None,
          timeout: float = 30) -> bytes:
    """Download `url` (POST if `data` is given) and return the raw bytes."""
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    return raw


def fetch_json(url: str, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else None
    return json.loads(fetch(url, data, headers, timeout).decode())


def reason(exc: BaseException) -> str:
    """A short, human explanation of a download error."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 451):
            return f"the site refused the connection from your location (HTTP {exc.code})"
        if exc.code == 429:
            return "the site asked us to slow down (HTTP 429)"
        return f"the site answered with an error (HTTP {exc.code})"
    text = str(getattr(exc, "reason", exc))
    if "CERTIFICATE" in text.upper():
        return "your computer could not verify the site's security certificate"
    if "timed out" in text.lower():
        return "the site took too long to answer"
    if "Name or service" in text or "nodename" in text or "getaddrinfo" in text:
        return "no internet connection (or the site's name could not be found)"
    return text[:120]

"""Network meter: live ping plus download/upload speed of the computer the bot runs on.

Ping is a TCP connect to the exchange (and Cloudflare as a fallback), measured every few
seconds but only while someone has the dashboard open. Speed tests move real data, so they
run on demand and at most every `AUTO_EVERY` seconds while the dashboard is open.
"""
from __future__ import annotations

import os
import socket
import statistics
import threading
import time
import urllib.request

PING_HOSTS = [("api.bybit.com", 443), ("1.1.1.1", 443)]
PING_EVERY = 3.0
KEEP = 60                       # samples kept for the graph (3 minutes)
IDLE_AFTER = 60.0               # stop pinging when nobody asked for a minute
AUTO_EVERY = 15 * 60            # automatic speed test while the dashboard is open
DOWN_URL = "https://speed.cloudflare.com/__down?bytes={n}"
UP_URL = "https://speed.cloudflare.com/__up"
TEST_SECONDS = 6.0              # cap each direction so a slow line doesn't hang
DOWN_BYTES = 25_000_000
UP_BYTES = 4_000_000

_lock = threading.Lock()
_state = {"pings": [], "last_ok": 0.0, "error": "", "speed": None, "testing": False,
          "asked": 0.0, "thread": None}


def tcp_ping(host: str, port: int, timeout: float = 2.0) -> float | None:
    """Milliseconds to open a TCP connection, or None if it failed."""
    t = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return (time.perf_counter() - t) * 1000
    except OSError:
        return None


def ping_once(hosts=None) -> float | None:
    for h, p in hosts or PING_HOSTS:
        ms = tcp_ping(h, p)
        if ms is not None:
            return ms
    return None


def _mbps(nbytes: int, seconds: float) -> float:
    return round(nbytes * 8 / max(seconds, 1e-6) / 1e6, 1)


def _ctx():
    from .net import _CTX
    return _CTX


def download_test(url: str | None = None, seconds: float = TEST_SECONDS) -> float:
    url = url or DOWN_URL.format(n=DOWN_BYTES)
    req = urllib.request.Request(url, headers={"User-Agent": "trading-bot-netmeter"})
    got = 0
    with urllib.request.urlopen(req, timeout=10, context=_ctx()) as r:
        t = time.perf_counter()
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            got += len(chunk)
            if time.perf_counter() - t > seconds:
                break
        dt = time.perf_counter() - t
    if got < 100_000:
        raise OSError("too little data came back")
    return _mbps(got, dt)


def upload_test(url: str | None = None, nbytes: int = UP_BYTES) -> float:
    url = url or UP_URL
    data = os.urandom(nbytes)
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/octet-stream",
                                          "User-Agent": "trading-bot-netmeter"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=45, context=_ctx()) as r:
        r.read()
    return _mbps(nbytes, time.perf_counter() - t)


def _pinger():
    while True:
        with _lock:
            if time.time() - _state["asked"] > IDLE_AFTER:
                _state["thread"] = None
                return
        ms = ping_once()
        now = time.time()
        with _lock:
            p = _state["pings"]
            p.append([round(now, 1), None if ms is None else round(ms, 1)])
            del p[:-KEEP]
            if ms is None:
                _state["error"] = "No answer from the internet"
            else:
                _state["error"] = ""
                _state["last_ok"] = now
            auto = (not _state["testing"] and ms is not None
                    and (_state["speed"] is None or now - _state["speed"].get("at", 0) > AUTO_EVERY))
        if auto:
            start_test()
        time.sleep(PING_EVERY)


def run_test() -> dict:
    """Run a full speed test now (blocking). Returns the result dict."""
    res = {"at": time.time(), "down": None, "up": None, "error": ""}
    try:
        res["down"] = download_test()
        res["up"] = upload_test()
    except Exception as exc:  # noqa: BLE001
        from .net import reason
        res["error"] = reason(exc)
    with _lock:
        _state["speed"] = res
        _state["testing"] = False
    return res


def start_test() -> bool:
    """Start a speed test in the background. False if one is already running."""
    with _lock:
        if _state["testing"]:
            return False
        _state["testing"] = True
    threading.Thread(target=run_test, daemon=True).start()
    return True


def touch():
    """Someone is looking: make sure the pinger runs."""
    with _lock:
        _state["asked"] = time.time()
        if _state["thread"] is None:
            th = threading.Thread(target=_pinger, daemon=True)
            _state["thread"] = th
            th.start()


def snapshot() -> dict:
    touch()
    with _lock:
        pings = list(_state["pings"])
        vals = [v for _, v in pings if v is not None]
        last = pings[-1][1] if pings else None
        jitter = round(statistics.mean(abs(a - b) for a, b in zip(vals[1:], vals[:-1])), 1) if len(vals) > 2 else None
        lost = sum(1 for _, v in pings if v is None)
        return {"ping": last, "jitter": jitter, "pings": pings,
                "loss": round(100 * lost / len(pings)) if pings else 0,
                "error": _state["error"], "speed": _state["speed"], "testing": _state["testing"],
                "auto_every": AUTO_EVERY}

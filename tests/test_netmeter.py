import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tradingbot import netmeter as NM


@pytest.fixture
def local_server():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"x" * 600_000
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            self.rfile.read(n)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def test_tcp_ping_measures_and_fails_cleanly(local_server):
    ms = NM.tcp_ping("127.0.0.1", local_server.server_port)
    assert ms is not None and ms >= 0
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    assert NM.tcp_ping("127.0.0.1", port, timeout=0.5) is None


def test_speed_tests_report_mbps(local_server, monkeypatch):
    import ssl
    monkeypatch.setattr(NM, "_ctx", lambda: ssl.create_default_context())
    base = f"http://127.0.0.1:{local_server.server_port}"
    assert NM.download_test(base + "/down") > 0
    assert NM.upload_test(base + "/up", nbytes=200_000) > 0


def test_snapshot_jitter_loss_and_auto_test(monkeypatch):
    vals = iter([20.0, 30.0, None, 25.0] + [22.0] * 100)
    monkeypatch.setattr(NM, "ping_once", lambda hosts=None: next(vals))
    monkeypatch.setattr(NM, "PING_EVERY", 0.01)
    monkeypatch.setattr(NM, "download_test", lambda *a, **k: (time.sleep(0.05), 100.0)[1])
    monkeypatch.setattr(NM, "upload_test", lambda *a, **k: 20.0)
    NM._state.update(pings=[], speed=None, testing=False, asked=0.0, thread=None)
    NM.snapshot()
    time.sleep(0.4)
    snap = NM.snapshot()
    assert snap["ping"] == 22.0
    assert snap["loss"] > 0 and snap["jitter"] is not None
    assert snap["speed"] and snap["speed"]["down"] == 100.0 and snap["speed"]["up"] == 20.0
    assert NM.start_test() is True
    assert NM.start_test() is False  # one at a time
    time.sleep(0.2)
    assert NM.snapshot()["testing"] is False

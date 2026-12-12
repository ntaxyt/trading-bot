import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tradingbot import app as A


def _server(body_for):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            code, body = body_for(self.path)
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_leaves_other_programs_alone(monkeypatch):
    srv = _server(lambda p: (200, b"<title>Some other app</title>"))
    killed = []
    monkeypatch.setattr(A.os, "kill", lambda *a: killed.append(a))
    try:
        assert A.replace_old_server(srv.server_address[1]) is False and not killed
    finally:
        srv.shutdown()


def test_same_version_is_reused(monkeypatch):
    info = {"app": "trading-bot", "version": A.__version__, "pid": 99999, "folder": str(A.ROOT)}
    srv = _server(lambda p: (200, json.dumps(info).encode()))
    killed = []
    monkeypatch.setattr(A.os, "kill", lambda *a: killed.append(a))
    try:
        assert A.replace_old_server(srv.server_address[1]) is False and not killed
    finally:
        srv.shutdown()


def test_older_version_is_stopped(monkeypatch):
    info = {"app": "trading-bot", "version": "0.9", "pid": 99999, "folder": "/elsewhere"}
    srv = _server(lambda p: (200, json.dumps(info).encode()))
    port = srv.server_address[1]
    killed = []

    def fake_kill(pid, sig):
        killed.append(pid)
        srv.shutdown()
        srv.server_close()
    monkeypatch.setattr(A.os, "kill", fake_kill)
    assert A.replace_old_server(port) is True and killed == [99999]

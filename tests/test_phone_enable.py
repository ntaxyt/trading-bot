import json
import os
import stat
import sys

import pytest

from tradingbot import remote as R


def _fake_cli(tmp_path, serve_lines, serve_code=0, sleep=0):
    """A pretend Tailscale CLI that works on macOS, Linux and Windows."""
    status = {"BackendState": "Running", "Self": {"DNSName": "mac.tail1.ts.net.", "UserID": 1},
              "User": {"1": {"LoginName": "nick@example.com"}}}
    py = tmp_path / "fake_tailscale.py"
    py.write_text(f"""import json, sys, time
if sys.argv[1:2] == ["status"]:
    print(json.dumps({status!r}))
    sys.exit(0)
for line in {serve_lines!r}:
    print(line, flush=True)
time.sleep({sleep})
sys.exit({serve_code})
""")
    if os.name == "nt":
        cli = tmp_path / "tailscale.cmd"
        cli.write_text(f'@"{sys.executable}" "{py}" %*\n')
    else:
        cli = tmp_path / "tailscale"
        cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n')
        cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
    return str(cli)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "FILE", tmp_path / "remote.json")
    return tmp_path


def test_enable_ok(home, monkeypatch):
    cli = _fake_cli(home, ["Available within your tailnet"])
    monkeypatch.setattr(R, "tailscale_cli", lambda: cli)
    d = R.enable(8765)
    assert d["enabled"] and d["hostname"] == "mac.tail1.ts.net"


def test_enable_waits_for_approval_does_not_hang(home, monkeypatch):
    cli = _fake_cli(home, ["Serve is not enabled on your tailnet. To enable, visit:",
                          "  https://login.tailscale.com/f/serve?node=abc123"], sleep=6)
    monkeypatch.setattr(R, "tailscale_cli", lambda: cli)
    monkeypatch.setattr(R, "_run", lambda args, timeout=20, _o=R._run: _o(args, timeout=2))
    with pytest.raises(R.NeedsApproval) as e:
        R.enable(8765)
    assert e.value.link == "https://login.tailscale.com/f/serve?node=abc123"


def test_enable_not_installed(home, monkeypatch):
    monkeypatch.setattr(R, "tailscale_cli", lambda: None)
    with pytest.raises(ValueError, match="isn't installed"):
        R.enable(8765)

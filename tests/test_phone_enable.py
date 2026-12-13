import json
import os
import stat

import pytest

from tradingbot import remote as R


def _fake_cli(tmp_path, serve_script):
    status = json.dumps({"BackendState": "Running", "Self": {"DNSName": "mac.tail1.ts.net.", "UserID": 1},
                         "User": {"1": {"LoginName": "nick@example.com"}}})
    p = tmp_path / "tailscale"
    p.write_text(f"""#!/bin/sh
if [ "$1" = "status" ]; then echo '{status}'; exit 0; fi
{serve_script}
""")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "FILE", tmp_path / "remote.json")
    return tmp_path


def test_enable_ok(home, monkeypatch):
    cli = _fake_cli(home, 'echo "Available within your tailnet"; exit 0')
    monkeypatch.setattr(R, "tailscale_cli", lambda: cli)
    d = R.enable(8765)
    assert d["enabled"] and d["hostname"] == "mac.tail1.ts.net"


def test_enable_waits_for_approval_does_not_hang(home, monkeypatch):
    cli = _fake_cli(home, 'echo "Serve is not enabled on your tailnet. To enable, visit:"; '
                          'echo "  https://login.tailscale.com/f/serve?node=abc123"; sleep 30')
    monkeypatch.setattr(R, "tailscale_cli", lambda: cli)
    monkeypatch.setattr(R, "_run", lambda args, timeout=20, _o=R._run: _o(args, timeout=2))
    with pytest.raises(R.NeedsApproval) as e:
        R.enable(8765)
    assert e.value.link == "https://login.tailscale.com/f/serve?node=abc123"


def test_enable_not_installed(home, monkeypatch):
    monkeypatch.setattr(R, "tailscale_cli", lambda: None)
    with pytest.raises(ValueError, match="isn't installed"):
        R.enable(8765)

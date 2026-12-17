import io
import zipfile

import pytest

from tradingbot import updater as U


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr("ntaxyt-trading-bot-abc123/" + name, data)
    return buf.getvalue()


def test_install_keeps_your_files(tmp_path):
    (tmp_path / "settings.toml").write_text("mine")
    (tmp_path / ".env").write_text("KEY=secret")
    (tmp_path / "tradingbot").mkdir()
    (tmp_path / "tradingbot" / "app.py").write_text("old code")
    z = _zip({"tradingbot/__init__.py": '__version__ = "9.9.9"\n', "tradingbot/app.py": "new code",
              "settings.toml": "from github", ".env": "evil", "journal/x.json": "{}",
              "Start Trading Bot.command": "#!/bin/bash\n", "../escape.txt": "no"})
    assert U.install(z, tmp_path) == "9.9.9"
    assert (tmp_path / "tradingbot" / "app.py").read_text() == "new code"
    assert (tmp_path / "settings.toml").read_text() == "mine"
    assert (tmp_path / ".env").read_text() == "KEY=secret"
    assert not (tmp_path / "journal").exists()
    assert not (tmp_path.parent / "escape.txt").exists()
    bak = next((tmp_path / ".backup").iterdir())
    assert (bak / "tradingbot" / "app.py").read_text() == "old code"


def test_rejects_other_downloads(tmp_path):
    with pytest.raises(RuntimeError):
        U.install(_zip({"README.md": "hi"}), tmp_path)


def test_versions_and_token():
    assert U.vtuple("1.10.0") > U.vtuple("1.9.3")
    with pytest.raises(ValueError):
        U.set_token("password123")

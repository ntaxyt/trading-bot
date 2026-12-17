import threading

from tradingbot import settings as st


def test_damaged_file_does_not_crash(tmp_path):
    p = tmp_path / "settings.toml"
    st.save({**st.defaults(), "mode": "balanced"}, p)
    p.write_text(p.read_text() + '\n""\n')          # the stray line seen on Nick's Mac
    s = st.load(p)
    assert s["mode"] == "balanced"
    assert (tmp_path / "settings.toml.damaged").exists()
    st.load(p)                                        # file was rewritten clean
    import tomllib
    tomllib.loads(p.read_text())


def test_parallel_saves_leave_valid_file(tmp_path):
    p = tmp_path / "settings.toml"
    modes = ["safe", "balanced", "aggressive"] * 10
    ts = [threading.Thread(target=st.save, args=({**st.defaults(), "mode": m}, p)) for m in modes]
    [t.start() for t in ts]; [t.join() for t in ts]
    import tomllib
    assert tomllib.loads(p.read_text())["mode"] in modes
    assert not list(tmp_path.glob("*.tmp"))

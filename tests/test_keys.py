from tradingbot import secrets as K


def test_two_key_slots(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OTHER=1\n")
    for k in ("BYBIT_API_KEY", "BYBIT_API_SECRET", "BYBIT_DEMO_API_KEY", "BYBIT_DEMO_API_SECRET"):
        monkeypatch.delenv(k, raising=False)
    orig = K.load_env
    monkeypatch.setattr(K, "load_env", lambda: orig(env))
    K.save_keys("realkey", "realsec", practice=False, path=env)
    K.save_keys("demokey", "demosec", practice=True, path=env)
    K.save_keys("demokey2", "demosec2", practice=True, path=env)
    text = env.read_text()
    assert "OTHER=1" in text and text.count("BYBIT_DEMO_API_KEY=") == 1
    assert K.api_keys() == ("realkey", "realsec")
    assert K.api_keys(practice=True) == ("demokey2", "demosec2")

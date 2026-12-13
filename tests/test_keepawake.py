from tradingbot import keepawake as KA


def test_sleep_watch_notices_a_gap():
    w = KA.SleepWatch(step=20, slack=90)
    w.last = 1000.0
    assert w.check(1021.0) == 0          # normal loop
    assert w.check(1021.0 + 45 * 60) == 45 * 60   # computer slept 45 minutes
    t = KA.away_text(45 * 60, ended=1_700_000_000)
    assert "45 min" in t and "asleep" in t


def test_ping_needs_https():
    ok, err = KA.ping("http://example.com")
    assert not ok and "https" in err
    assert KA.ping("")[0] is False

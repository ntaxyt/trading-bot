from tradingbot import keepawake as KA


def test_sleep_watch_notices_a_gap():
    w = KA.SleepWatch(step=20, slack=90)
    w.last, w.last_mono = 1000.0, 50.0
    assert w.check(1021.0, 71.0) == 0                 # normal loop
    assert w.check(1321.0, 371.0) == 0                # a slow 5-minute tick is not sleep
    assert w.check(1321.0 + 45 * 60 + 20, 391.0) == 45 * 60   # computer slept 45 minutes
    t = KA.away_text(45 * 60, ended=1_700_000_000)
    assert "45 min" in t and "asleep" in t


def test_ping_needs_https():
    ok, err = KA.ping("http://example.com")
    assert not ok and "https" in err
    assert KA.ping("")[0] is False


def test_assertion_parse():
    txt = """Listed by owning process:
   pid 4242(caffeinate): [0x0001] 00:10:00 PreventUserIdleSystemSleep named: "caffeinate command-line tool"
   pid 99(powerd): [0x0002] 00:00:01 PreventUserIdleSystemSleep named: "Powerd"
"""
    assert KA.assertion_held(txt, 4242)
    assert not KA.assertion_held(txt, 4243)


def test_battery_parse_and_warnings():
    b = KA.parse_pmset_batt("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t18%; discharging; 1:12 remaining present: true")
    assert b == {"known": True, "on_battery": True, "percent": 18, "charging": False, "remaining": "1:12"}
    ac = KA.parse_pmset_batt("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining present: true")
    assert ac["on_battery"] is False and ac["charging"] and ac["remaining"] == ""
    w = KA.BatteryWatch(low=20)
    assert w.check(ac) == ""
    hi = dict(b, percent=80)
    assert "on battery" in w.check(hi)
    assert w.check(hi) == ""            # once
    assert "Battery low" in w.check(b)
    assert w.check(b) == ""             # once


def test_sudoers_rule_is_narrow():
    import pytest
    r = KA.sudoers_rule("ntax")
    assert "NOPASSWD: /usr/bin/pmset -a disablesleep 0, /usr/bin/pmset -a disablesleep 1" in r
    assert "ALL\n" not in r.split("NOPASSWD:")[1]
    with pytest.raises(ValueError):
        KA.sudoers_rule("bad user; rm")

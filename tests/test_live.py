import pandas as pd
import pytest

from tradingbot import settings as S
from tradingbot.broker import FakeBroker
from tradingbot.live_trader import LiveTrader
from tests.test_backtest import make_df


@pytest.fixture
def env(tmp_path):
    sp = tmp_path / "settings.toml"
    s = S.defaults()
    s.update(coins=["BTC"], max_money=1000.0, mode="balanced")
    S.save(s, sp)
    df = make_df(2000, seed=3)
    broker = FakeBroker({"BTC": float(df.close.iloc[-1])}, cash=1000.0, market="futures")
    msgs = []
    box = {"sig": 1.0}
    lt = LiveTrader(broker_factory=lambda s, m: broker, data_fn=lambda c, s: df,
                    signal_fn=lambda d, p: box["sig"], notify=msgs.append,
                    state_dir=tmp_path / "live", settings_path=sp)
    return lt, broker, sp, msgs, box


def turn_on(sp):
    S.set_value("live_enabled", "true", sp, confirmed=True)


def test_live_needs_confirmation(env):
    _, _, sp, _, _ = env
    with pytest.raises(ValueError):
        S.set_value("live_enabled", "true", sp)


def test_off_by_default_places_no_orders(env):
    lt, broker, _, _, _ = env
    lt.monitor()
    lt.on_candle()
    assert broker.orders == []


def test_enters_with_stop_and_within_money(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    q = broker.position("BTC")
    assert q > 0
    assert "BTC" in broker.stops and broker.stops["BTC"][1] < broker.price("BTC")
    prof = S.profile_from(S.load(sp))
    assert q * broker.price("BTC") <= 1000 * prof.max_leverage * 1.01


def test_refuses_withdrawal_key(env, tmp_path):
    lt, broker, sp, msgs, _ = env
    broker.can_withdraw = True
    turn_on(sp)
    lt.monitor()
    assert not S.load(sp)["live_enabled"]
    assert any("WITHDRAW" in m for m in msgs)
    assert broker.orders == []


def test_daily_loss_limit_closes_everything(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    broker.stops.clear()  # pretend the stop didn't fire, to test the account limit
    broker.cash -= 200    # account suddenly down 20%
    lt.monitor()
    assert broker.position("BTC") == 0
    assert any("loss" in m.lower() or "kill" in m.lower() for m in msgs)
    lt.on_candle()
    assert broker.position("BTC") == 0  # no new trades for the rest of the day


def test_kill_switch_turns_live_off(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    broker.cash -= 400  # -40% > balanced kill switch 30%
    lt.monitor()
    assert not S.load(sp)["live_enabled"]
    assert any("KILL" in m for m in msgs)


def test_off_with_close_option(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    assert broker.position("BTC") != 0
    S.set_value("live_close_on_off", "true", sp)
    S.set_value("live_enabled", "false", sp)
    lt.monitor()
    assert broker.position("BTC") == 0


def test_spot_fallback_never_shorts(env):
    lt, broker, sp, msgs, box = env
    broker.market = "spot"   # futures not available on this account
    box["sig"] = -1.0
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    assert broker.position("BTC") == 0
    assert any("SPOT" in m for m in msgs)


def test_waits_for_fresh_signal_after_stop(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    stop = broker.stops["BTC"][1]
    broker.move_price("BTC", stop * 0.99)
    assert broker.position("BTC") == 0
    lt.on_candle()
    assert broker.position("BTC") == 0  # same signal: no re-entry


def _fail_orders(broker):
    def boom(*a, **k):
        raise RuntimeError("exchange down")
    real, broker.order = broker.order, boom
    return real


def test_failed_close_keeps_stop_and_retries(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    broker.cash -= 100  # past the daily loss limit, short of the kill switch
    real = _fail_orders(broker)
    lt.monitor()
    assert broker.position("BTC") != 0 and "BTC" in broker.stops
    broker.order = real
    lt.monitor()
    assert broker.position("BTC") == 0


def test_failed_kill_switch_close_stays_on_until_closed(env):
    lt, broker, sp, msgs, _ = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    broker.cash -= 600
    real = _fail_orders(broker)
    lt.monitor()
    assert S.load(sp)["live_enabled"] and "BTC" in broker.stops
    broker.order = real
    lt.monitor()
    assert broker.position("BTC") == 0 and not S.load(sp)["live_enabled"]


def test_failed_flip_keeps_old_position_protected(env):
    lt, broker, sp, msgs, box = env
    turn_on(sp)
    lt.monitor()
    lt.on_candle()
    _fail_orders(broker)
    box["sig"] = -1.0
    lt.on_candle()
    assert broker.position("BTC") > 0 and "BTC" in broker.stops

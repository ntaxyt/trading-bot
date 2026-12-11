import pandas as pd
import pytest

from tradingbot.achievements import ACHIEVEMENTS, Facts, evaluate, goal_progress


def facts(values, start_day="2026-01-04", **kw):  # 2026-01-04 is a Sunday
    idx = pd.date_range(start_day, periods=len(values), freq="1D", tz="UTC")
    return Facts(pd.Series(values, index=idx, dtype=float), values[0], **kw)


ACH = {a[0]: a for a in ACHIEVEMENTS}


def prog(aid, f):
    return ACH[aid][5](f)


def test_each_achievement_matches_its_description():
    # "Run paper trading for 1 full day."
    assert prog("p_first_day", facts([100])) == 0 and prog("p_first_day", facts([100, 100])) == 1
    # "Finish 3 days in a row in profit"
    assert prog("p_streak3", facts([100, 101, 102])) == pytest.approx(2 / 3)
    assert prog("p_streak3", facts([100, 101, 102, 103])) == 1
    # "Grow your paper balance by 10%"
    assert prog("p_plus10", facts([100, 105])) == pytest.approx(0.5)
    assert prog("p_plus10", facts([100, 110])) == 1
    # "14 days in a row without the daily loss limit stopping the bot"
    f = facts([100] * 16, limit_days=("2026-01-10",))
    assert prog("p_clean14", f) < 1
    assert prog("p_clean14", facts([100] * 15)) == 1
    # "After the balance falls 5% or more from a high, climb back to a new high."
    assert prog("p_comeback", facts([100, 110, 104, 111])) == 1   # -5.5% then new high
    assert prog("p_comeback", facts([100, 110, 106, 111])) < 1    # only -3.6%
    # "Finish a Sunday (UTC) in profit"
    assert prog("p_secret_sunday", facts([100, 99, 100], start_day="2026-01-03")) == 0  # Sun red
    assert prog("p_secret_sunday", facts([100, 101], start_day="2026-01-03")) == 1      # Sun green
    # "losing week then a winning week"
    vals = [100] * 7 + [95] * 7 + [99] * 7
    assert prog("p_secret_storm", facts(vals)) == 1
    # "first real-money trade (testnet doesn't count)"
    assert prog("r_first_trade", facts([100, 100], real_trades=0)) == 0
    assert prog("r_first_trade", facts([100, 100], real_trades=1)) == 1
    # "30 days without the kill switch ever tripping"
    assert prog("r_cool30", facts([100] * 31)) == 1
    assert prog("r_cool30", facts([100] * 31, kill_trips=1)) == 0
    # "daily loss limit stopped the bot, and the next day finished in profit"
    f = facts([100, 94, 96], start_day="2026-01-01", limit_days=("2026-01-02",))
    assert prog("r_secret_lossday", f) == 1
    # "+10% without the daily loss limit or kill switch ever stopping the bot"
    assert prog("r_secret_bag", facts([100, 110])) == 1
    assert prog("r_secret_bag", facts([100, 110], limit_days=("2026-01-05",))) == 0


def test_no_achievement_mentions_leverage_or_risk_taking():
    for _, _, name, desc, _, _ in ACHIEVEMENTS:
        text = (name + desc).lower()
        assert "leverage" not in text and "all in" not in text and "max risk" not in text


def test_secrets_hidden_until_unlocked_and_notified_once(tmp_path):
    p = tmp_path / "a.json"
    msgs = []
    out = evaluate({"paper": facts([100, 100]), "real": None}, p, msgs.append)
    secret = [a for a in out["paper"] if a["secret"]]
    assert all(a["name"] == "???" for a in secret)
    assert any("Fake It" in m for m in msgs)
    msgs.clear()
    evaluate({"paper": facts([100, 100]), "real": None}, p, msgs.append)
    assert msgs == []


def test_goals():
    f = facts([100, 101, 102, 101, 103])
    assert goal_progress({"type": "profit_pct", "target": 6}, f) == pytest.approx(0.5)
    assert goal_progress({"type": "green_days", "target": 6}, f) == pytest.approx(0.5)
    assert goal_progress({"type": "balance", "target": 106}, f) == pytest.approx(0.5)


def test_unfinished_today_does_not_count_as_a_day():
    from tradingbot.achievements import facts_from_balances
    now = pd.Timestamp.now(tz="UTC")
    f = facts_from_balances([now], [1000.0], start=1000.0)
    assert f.days == 0 and prog("p_first_day", f) == 0

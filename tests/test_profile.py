from tradingbot import journal as J
from tradingbot import profile as P


def test_profile_levels_and_streaks(tmp_path):
    for i, (s, e) in enumerate([(1000, 1010), (1010, 1005), (1005, 1020), (1020, 1030)]):
        d = J.new_day(f"2026-12-0{i + 1}")
        d["paper"] = {"start": s, "end": e, "pnl": e - s, "pnl_pct": e / s - 1}
        J.save_day(d, tmp_path)
    import pandas as pd
    J.set_rating("2026-12-04", 5, "great", base=tmp_path, now=pd.Timestamp("2026-12-05", tz="UTC"))
    ach = {"paper": [{"unlocked": True}, {"unlocked": False}], "real": [], "goals": []}
    p = P.build(ach, {"closed": 3, "win_rate": 2 / 3}, base=tmp_path)
    a = p["paper"]
    assert a["days"] == 4 and a["green_days"] == 3 and a["streak"] == 2 and a["best_streak"] == 2
    assert a["total"] == 30 and a["best_day"]["date"] == "2026-12-03"
    assert p["xp"] == 4 * 10 + 15 + 10 + 40 and p["rank"] == "Apprentice" and p["next"]["rank"] == "Trader"
    assert p["real"] == {"days": 0} and p["avg_stars"] == 5

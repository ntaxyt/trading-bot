"""Your profile: level, progress and stats over time.

Levels reward learning and discipline (days tracked, days reflected on,
achievements), never risk or profit size, so there's no reason to gamble
for points.
"""
from __future__ import annotations

from . import journal as J

LEVELS = [(0, "Rookie"), (100, "Apprentice"), (300, "Trader"), (700, "Pro"), (1500, "Veteran"), (3000, "Legend")]
XP_RULES = {"day": 10, "rated": 15, "reflection": 10, "achievement": 40}


def _account_stats(days: list[dict], key: str) -> dict:
    rows = sorted([(d["date"], d.get(key) or {}) for d in days if (d.get(key) or {}).get("start")])
    if not rows:
        return {"days": 0}
    pnl = [a.get("pnl", 0.0) for _, a in rows]
    green = [p > 0.005 for p in pnl]
    best_streak = cur = 0
    for g in green:
        cur = cur + 1 if g else 0
        best_streak = max(best_streak, cur)
    now = 0
    for g in reversed(green):
        if not g:
            break
        now += 1
    best = max(rows, key=lambda r: r[1].get("pnl", 0))
    worst = min(rows, key=lambda r: r[1].get("pnl", 0))
    first, last = rows[0][1], rows[-1][1]
    return {"days": len(rows), "green_days": sum(green), "red_days": sum(p < -0.005 for p in pnl),
            "total": round(sum(pnl), 2), "total_pct": (last["end"] / first["start"] - 1) if first["start"] else 0.0,
            "start": first["start"], "now": last["end"], "streak": now, "best_streak": best_streak,
            "best_day": {"date": best[0], "pnl": best[1].get("pnl"), "pct": best[1].get("pnl_pct")},
            "worst_day": {"date": worst[0], "pnl": worst[1].get("pnl"), "pct": worst[1].get("pnl_pct")},
            "curve": [{"date": dt, "end": a.get("end")} for dt, a in rows][-120:]}


def build(achievements: dict | None, trade_stats: dict | None = None, base=None) -> dict:
    days = [J.load_day(d["date"], base) for d in J.list_days(base)]
    days = [d for d in days if d]
    rated = [d for d in days if d.get("rating")]
    reflections = [d for d in rated if d["rating"].get("note")]
    unlocked = sum(a.get("unlocked", False) for cat in ("paper", "real") for a in (achievements or {}).get(cat, []))
    total_ach = sum(len((achievements or {}).get(cat, [])) for cat in ("paper", "real"))
    xp = (len(days) * XP_RULES["day"] + len(rated) * XP_RULES["rated"]
          + len(reflections) * XP_RULES["reflection"] + unlocked * XP_RULES["achievement"])
    lvl = max(i for i, (need, _) in enumerate(LEVELS) if xp >= need)
    nxt = LEVELS[lvl + 1] if lvl + 1 < len(LEVELS) else None
    bot_stars = [J.opinion(d)["stars"] for d in rated]
    return {
        "xp": xp, "level": lvl + 1, "rank": LEVELS[lvl][1],
        "next": {"rank": nxt[1], "xp": nxt[0]} if nxt else None, "level_floor": LEVELS[lvl][0],
        "xp_rules": XP_RULES,
        "days_tracked": len(days), "first_day": days[-1]["date"] if days else None,
        "rated": len(rated), "reflections": len(reflections),
        "avg_stars": round(sum(d["rating"]["stars"] for d in rated) / len(rated), 2) if rated else None,
        "avg_bot_stars": round(sum(bot_stars) / len(bot_stars), 2) if bot_stars else None,
        "achievements": {"unlocked": unlocked, "total": total_ach},
        "goals": (achievements or {}).get("goals", []),
        "paper": _account_stats(days, "paper"), "real": _account_stats(days, "real"),
        "trades": trade_stats or {},
    }

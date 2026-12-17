"""News co-pilot: reads the market mood (Fear & Greed index + crypto headlines) and says
"normal", "careful" or "stand aside". It never predicts price. It only helps the AI avoid days when
something unusual is going on (hacks, bans, crashes), where a chart-only model is blind.

Everything is optional: if the internet is down the co-pilot says "unknown" and the AI trades as normal.
"""
from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET

from . import net

FNG_URL = "https://api.alternative.me/fng/?limit=1"
FEEDS = {"CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
         "Cointelegraph": "https://cointelegraph.com/rss"}
DANGER = re.compile(r"\b(hack(ed|s)?|exploit(ed)?|stolen|drain(ed)?|bankrupt\w*|insolven\w*|lawsuit|sues?|"
                    r"ban(s|ned)?|crackdown|halts?|suspend(s|ed)?|outage|collapse[sd]?|crash(es|ed)?|plunge[sd]?|"
                    r"liquidat\w+|depeg\w*|fraud|arrest\w*|seiz(e|ed|es)|delist\w*)\b", re.I)
GOOD = re.compile(r"\b(etf approv\w*|approved|record high|all-time high|surge[sd]?|rally|adopt\w+)\b", re.I)
_cache: dict = {"at": 0.0, "data": None}


def parse_feed(xml_text: str, source: str, limit: int = 15) -> list[dict]:
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        if title:
            out.append({"title": title[:160], "source": source, "link": (it.findtext("link") or "").strip()})
        if len(out) >= limit:
            break
    return out


def judge(fng: int | None, headlines: list[dict]) -> dict:
    """Pure function: turn the numbers and headlines into a verdict (easy to test)."""
    danger = [h for h in headlines if DANGER.search(h["title"])]
    for h in headlines:
        h["flag"] = "danger" if h in danger else ("good" if GOOD.search(h["title"]) else "")
    reasons, level = [], 0
    if fng is not None and (fng <= 10 or fng >= 90):
        level = 2
        reasons.append(f"Fear & Greed is at an extreme ({fng}/100): crowds are panicking or euphoric")
    elif fng is not None and (fng <= 20 or fng >= 80):
        level = max(level, 1)
        reasons.append(f"Fear & Greed is stretched ({fng}/100)")
    if len(danger) >= 3:
        level = 2
        reasons.append(f"{len(danger)} alarming headlines in a row (hacks, bans, crashes)")
    elif len(danger) >= 1:
        level = max(level, 1)
        reasons.append(f"{len(danger)} worrying headline{'s' if len(danger) > 1 else ''}")
    mood = ["normal", "careful", "stand_aside"][level]
    return {"mood": mood, "size_mult": [1.0, 0.5, 0.0][level], "fng": fng, "reasons": reasons,
            "headlines": headlines[:6]}


def snapshot(force: bool = False) -> dict:
    if not force and _cache["data"] and time.time() - _cache["at"] < 900:
        return _cache["data"]
    fng, heads, errs = None, [], []
    try:
        fng = int(net.fetch_json(FNG_URL, timeout=10)["data"][0]["value"])
    except Exception as exc:  # noqa: BLE001
        errs.append("Fear & Greed")
    for name, url in FEEDS.items():
        try:
            heads += parse_feed(net.fetch(url, timeout=10).decode("utf-8", "replace"), name)
        except Exception:  # noqa: BLE001
            errs.append(name)
    if fng is None and not heads:
        d = {"mood": "unknown", "size_mult": 1.0, "fng": None, "reasons": ["No news reachable right now; trading as normal."],
             "headlines": [], "updated": time.time()}
    else:
        d = judge(fng, heads)
        d["updated"] = time.time()
    d["missing"] = errs
    _cache.update(at=time.time(), data=d)
    return d

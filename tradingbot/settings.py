"""Your instructions to the bot, kept in one plain file: settings.toml.

Edit the file in any text editor, or use commands like
    python -m tradingbot set daily_max_loss 3
    python -m tradingbot set profit_target 2
    python -m tradingbot pause
"""
from __future__ import annotations

import os
import shutil
import threading
import tomllib
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from .engine import PROFILE_LABELS, PROFILES, RiskProfile, profile_info, profile_key

SETTINGS_FILE = Path(__file__).resolve().parent.parent / "settings.toml"

# The bot's default coins: the ~20 biggest, most traded coins (all on Bybit). Big liquid coins are where the
# bot's trend rules worked in tests; small coins were unreliable. Extra coins are added from the Coins tab.
TOP_COINS = ["BTC", "ETH", "BNB", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "DOT",
             "LTC", "TRX", "BCH", "ATOM", "NEAR", "UNI", "AAVE", "APT", "SUI", "ARB"]
MAX_COINS = 40

# name: (default, explanation, kind)
SETTINGS = {
    "mode": ("safe", "Risk profile: conservative, standard, growth or maximum_growth. "
             "conservative = no leverage, no short selling. (Old names safe, balanced, aggressive "
             "and extreme still work.)", "mode"),
    "coins": (list(TOP_COINS), "Which coins to trade. Default: the 20 biggest coins. "
              "Add or remove coins in the dashboard's Coins tab.", "coins"),
    "max_money": (1000.0, "The most money the bot may use, in the account currency (USDT, about 1 dollar each). "
                  "It never touches more than this.", "money"),
    "daily_max_loss": (5.0, "Daily loss limit in %. If the account is down this much today, the bot "
                       "closes everything and waits until tomorrow (UTC midnight).", "pct"),
    "profit_target": (0.0, "Daily profit target in %. 0 = off. Once the account is up this much today, the "
                      "bot closes its trades to lock in the gain and rests until tomorrow. It will NEVER take "
                      "more risk to reach the target. Warning: in tests, targets cut big winning days short "
                      "and lowered total profit.", "pct"),
    "risk_per_trade": (0.0, "How much of each coin's share one trade may lose if its stop loss is hit, in %. "
                       "With 20 coins, 2% per trade means about 2% of the whole account if every stop hits "
                       "at once. 0 = use the profile's normal value.", "pct"),
    "kill_switch": (0.0, "Stop the bot completely if the account falls this many % below its best level. "
                    "0 = use the profile's normal value.", "pct"),
    "auto_tune": (True, "true = use the auto-tuner's settings (stop width, resizing, weak-signal filter) for "
                  "your risk profile, but only ones that beat the current settings on a year of data they "
                  "never saw. Never changes risk per trade, leverage or the daily loss cap.", "bool"),
    "basket": (False, "Also trade the experimental memecoin/small-coin basket (true/false). "
               "Tests showed small, unreliable profits there.", "bool"),
    "basket_share": (10.0, "% of max_money given to the basket when basket = true.", "pct"),
    "paused": (False, "true = the bot closes all trades and does nothing until you resume.", "bool"),
    "live_enabled": (False, "REAL-MONEY trading switch. Off by default. Turning it on needs a confirmation.", "live"),
    "live_testnet": (True, "true = practice on Bybit's testnet (virtual funds on a real exchange). "
                     "Set false only when you are ready for real money.", "bool"),
    "live_practice": ("demo", "Fake-money practice on the exchange: demo = Bybit Demo Trading (inside your normal "
                      "Bybit account), testnet = the separate testnet.bybit.com site.", "practice"),
    "live_exchange": ("bybit", "bybit (global) or bybit_eu (the European site). Must match where you made your API key.", "exchange"),
    "live_close_on_off": (False, "When you switch real-money trading off: true = also close all open trades, "
                          "false = stop opening new ones but leave current trades (with their stop losses).", "bool"),
    "ai_paper": (True, "true = the V2 AI day-trader practises in simulation (virtual funds) next to the bot. It never "
                 "trades real money; it has to pass the lab's tests first.", "bool"),
    "keep_screen": (False, "true = also keep the screen switched on while the bot runs (uses more battery).", "bool"),
    "keep_awake": (True, "true = the bot keeps your computer from sleeping while it runs (it can't stop sleep "
                   "when a laptop lid is closed or the battery dies).", "bool"),
    "watchdog_url": ("", "Optional. Your healthchecks.io ping link. The bot pings it every 5 minutes; if the pings "
                     "stop, healthchecks.io alerts your phone.", "text"),
    "your_name": ("Nick", "Your name, for the dashboard greeting.", "text"),
    "telegram_token": ("", "Optional. Your Telegram bot token (from @BotFather) for phone alerts and commands.", "text"),
    "telegram_chat_id": ("", "Optional. Your Telegram chat id (the bot tells you how to find it).", "text"),
}
ALIASES = {"daily_loss": "daily_max_loss", "max_loss": "daily_max_loss", "loss": "daily_max_loss",
           "target": "profit_target", "daily_target": "profit_target", "money": "max_money",
           "budget": "max_money", "risk": "risk_per_trade", "kill": "kill_switch", "profile": "mode"}
LIMITS = {"daily_max_loss": (0.5, 50), "profit_target": (0, 100), "risk_per_trade": (0, 20),
          "kill_switch": (0, 90), "basket_share": (0, 50), "max_money": (10, 10_000_000)}


def defaults() -> dict:
    return {k: v[0] for k, v in SETTINGS.items()}


def load(path: Path = SETTINGS_FILE) -> dict:
    s = defaults()
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            found = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            # A damaged file must never stop the bot from starting: keep every line that still
            # reads fine, put a copy of the damaged file aside, and write a clean one back.
            found = {}
            for line in text.splitlines():
                try:
                    found.update(tomllib.loads(line))
                except tomllib.TOMLDecodeError:
                    pass
            try:
                shutil.copyfile(path, path.with_name(path.name + ".damaged"))
            except OSError:
                pass
            from . import safeio
            if not any(k in SETTINGS for k in found) and restore_latest_backup(path):
                safeio.note("settings.toml was damaged and was restored from its daily backup.")
                return load(path)  # nothing readable survived: go back to the last daily backup
            safeio.note("settings.toml was damaged; every readable setting was kept and the rest went back "
                        "to defaults (real-money trading stays off unless it was clearly on).")
            s.update({k: v for k, v in found.items() if k in SETTINGS})
            try:
                save(s, path)
            except OSError:
                pass
            return s
        s.update({k: v for k, v in found.items() if k in SETTINGS})
    # Accept the profile names shown in the app ("growth", "Maximum Growth") as well as the old keys.
    s["mode"] = profile_key(s["mode"]) if profile_key(s["mode"]) in PROFILES else SETTINGS["mode"][0]
    return s


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return f"{v:g}"
    if isinstance(v, list):
        return "[" + ", ".join(f'"{x}"' for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


_SAVE_LOCK = threading.Lock()
BACKUP_KEEP = 14


def _backup_dir(path: Path) -> Path:
    return path.with_name("settings_backups")


def _backup(path: Path) -> None:
    """Before overwriting, keep the old file: one snapshot per day, the last 14 days."""
    try:
        if not path.exists() or not path.read_text(encoding="utf-8").strip():
            return
        d = _backup_dir(path)
        d.mkdir(exist_ok=True)
        snap = d / f"settings-{datetime.now(timezone.utc):%Y%m%d}.toml"
        if not snap.exists():
            shutil.copyfile(path, snap)
        for old in sorted(d.glob("settings-*.toml"))[:-BACKUP_KEEP]:
            old.unlink()
    except OSError:
        pass


def restore_latest_backup(path: Path = SETTINGS_FILE) -> bool:
    for snap in sorted(_backup_dir(path).glob("settings-*.toml"), reverse=True):
        try:
            tomllib.loads(snap.read_text(encoding="utf-8"))
            shutil.copyfile(snap, path)
            return True
        except (OSError, tomllib.TOMLDecodeError):
            continue
    return False


def save(s: dict, path: Path = SETTINGS_FILE) -> None:
    lines = ["# Trading bot settings. Edit values after the = sign, then save.",
             "# The bot reads this file every few minutes.", ""]
    for k, (_, text, _) in SETTINGS.items():
        lines.append(f"# {text}")
        lines.append(f"{k} = {_toml_value(s[k])}")
        lines.append("")
    # Write to a temp file and swap it in, so two saves at once can't leave a half-written file.
    with _SAVE_LOCK:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        _backup(path)
        os.replace(tmp, path)


def set_value(name: str, raw, path: Path = SETTINGS_FILE, confirmed: bool = False) -> str:
    """Change one setting from text (as typed in a command). Returns a
    plain-English confirmation, or raises ValueError with the reason."""
    name = ALIASES.get(name.lower(), name.lower())
    v = check_value(name, raw, confirmed)
    s = load(path)
    s[name] = v
    save(s, path)
    return f"OK: {name} = {_toml_value(v)}. {SETTINGS[name][1]}"


def check_value(name: str, raw, confirmed: bool = False):
    """Check and convert one setting's value without saving it."""
    name = ALIASES.get(name.lower(), name.lower())
    if name not in SETTINGS:
        raise ValueError(f"Unknown setting '{name}'. Try: {', '.join(SETTINGS)}")
    kind = SETTINGS[name][2]
    vals = raw if isinstance(raw, list) else str(raw).split()
    if kind == "live":
        t = vals[0].lower()
        v = t in ("true", "on", "yes", "1")
        if v and not confirmed:
            raise ValueError("turning on real-money trading needs confirmation "
                             "(use the dashboard switch or the Telegram /live on CONFIRM)")
    elif kind == "exchange":
        v = vals[0].lower().replace("-", "_")
        if v not in ("bybit", "bybit_eu"):
            raise ValueError("live_exchange must be bybit or bybit_eu")
    elif kind == "practice":
        v = vals[0].lower()
        if v not in ("demo", "testnet"):
            raise ValueError("live_practice must be demo or testnet")
    elif kind == "mode":
        v = profile_key("_".join(vals))
        if v not in PROFILES:
            raise ValueError("risk profile must be one of: "
                             + ", ".join(PROFILE_LABELS[k] for k in PROFILES))
    elif kind == "coins":
        v = [x.upper().replace("USDT", "").strip(",") for x in vals if x.strip(",")]
        if not v:
            raise ValueError("give at least one coin, e.g. BTC ETH")
        v = list(dict.fromkeys(v))
        if len(v) > MAX_COINS:
            raise ValueError(f"at most {MAX_COINS} coins at once (the money is split between them)")
    elif kind == "bool":
        t = vals[0].lower()
        if t not in ("true", "false", "on", "off", "yes", "no", "1", "0"):
            raise ValueError("use true or false")
        v = t in ("true", "on", "yes", "1")
    elif kind in ("pct", "money"):
        try:
            v = float(vals[0].rstrip("%€$"))
        except (ValueError, IndexError):
            raise ValueError(f"{name} needs a number") from None
        lo, hi = LIMITS.get(name, (0, 1e12))
        if not lo <= v <= hi:
            raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    else:
        v = " ".join(vals)
    return v


# ---------------------------------------------------------------- editable profiles
# Your own numbers for each of the 4 profiles live in profiles.json next to settings.toml.
# Only these fields can be changed, each within safe limits (engine units: 0.02 = 2%).
CUSTOM_FILE = SETTINGS_FILE.with_name("profiles.json")
EDITABLE = {
    "risk_per_trade": (0.005, 0.20, "Risk per trade", "%"),
    "stop_vol_mult": (0.5, 6.0, "Stop loss distance", "x daily move"),
    "max_leverage": (1.0, 10.0, "Max leverage", "x"),
    "daily_loss_limit": (0.005, 0.50, "Daily loss cap", "%"),
    "kill_switch_dd": (0.05, 0.90, "Stop the bot after a drop of", "%"),
}


def custom_profiles(path: Path | None = None) -> dict:
    from . import safeio
    d = safeio.read_json(path or CUSTOM_FILE, {})
    return {k: v for k, v in d.items() if k in PROFILES and isinstance(v, dict)} if isinstance(d, dict) else {}


def custom_for(mode: str, path: Path | None = None) -> dict | None:
    return custom_profiles(path).get(profile_key(mode)) or None


def _check_custom(key: str, values: dict) -> dict:
    out = {}
    for f, v in values.items():
        if f not in EDITABLE:
            raise ValueError(f"{f} can't be edited.")
        lo, hi, label, unit = EDITABLE[f]
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{label}: type a number.") from None
        if not lo <= v <= hi:
            show = (lambda x: f"{x * 100:g}%") if unit == "%" else (lambda x: f"{x:g}x")
            raise ValueError(f"{label} must be between {show(lo)} and {show(hi)}.")
        out[f] = round(v, 4)
    if PROFILES[key].market == "spot" and out.get("max_leverage", 1.0) > 1.0:
        raise ValueError("Conservative trades spot only, so leverage stays at 1x.")
    return out


def set_custom(name: str, values: dict, path: Path | None = None, settings_path: Path = SETTINGS_FILE) -> str:
    """Save your own numbers for one profile. Only fields that differ from the default are kept."""
    from . import safeio
    key = profile_key(name)
    if key not in PROFILES:
        raise ValueError("Unknown risk profile.")
    vals = _check_custom(key, values)
    base = PROFILES[key]
    vals = {f: v for f, v in vals.items() if abs(v - getattr(base, f)) > 1e-9}
    allp = custom_profiles(path)
    if vals:
        allp[key] = vals
    else:
        allp.pop(key, None)
    safeio.write_json(path or CUSTOM_FILE, allp)
    # the active profile's daily cap is also the daily loss limit setting: keep them in step
    s = load(settings_path)
    if profile_key(s["mode"]) == key:
        s.update(daily_max_loss=round(vals.get("daily_loss_limit", base.daily_loss_limit) * 100, 2),
                 risk_per_trade=0.0, kill_switch=0.0)
        save(s, settings_path)
    return (f"✓ {PROFILE_LABELS[key]} saved with your numbers; applies from the next check."
            if vals else f"✓ {PROFILE_LABELS[key]} is back to its default numbers.")


def base_profile(key: str, custom: dict | None = None, use_file: bool = True) -> RiskProfile:
    """The named profile with your edits applied (not tuning or other settings)."""
    p = PROFILES[key]
    c = custom if custom is not None else (custom_profiles().get(key) if use_file else None)
    return replace(p, **c) if c else p


def profile_card(key: str) -> dict:
    """profile_info for the dashboard, with your edits and the defaults to compare."""
    c = custom_profiles().get(key) or {}
    info = profile_info(key, base_profile(key, c))
    d = PROFILES[key]
    info["custom"] = bool(c)
    info["defaults"] = {f: getattr(d, f) for f in EDITABLE}
    info["editable"] = {f: {"min": lo, "max": hi if not (f == "max_leverage" and d.market == "spot") else 1.0,
                            "label": label, "unit": unit} for f, (lo, hi, label, unit) in EDITABLE.items()}
    return info


def apply_profile(name: str, path: Path = SETTINGS_FILE) -> str:
    """Switch risk profile and take its daily loss cap, so the profile is
    exactly what it says. Clears per-trade risk and kill-switch overrides."""
    key = profile_key(name)
    if key not in PROFILES:
        raise ValueError("risk profile must be one of: " + ", ".join(PROFILE_LABELS[k] for k in PROFILES))
    info = profile_info(key, base_profile(key))
    s = load(path)
    s.update(mode=key, daily_max_loss=round(info["daily_loss_limit"] * 100, 2),
             risk_per_trade=0.0, kill_switch=0.0)
    save(s, path)
    return (f"Risk profile set to {info['label']}: {info['lines']['Leverage'].lower()}, "
            f"daily loss cap {info['daily_loss_limit']:.0%}; applies to all coins from the next check")


def tuned_for(s: dict) -> dict | None:
    """The auto-tuner's accepted settings for this profile, or None."""
    if not s.get("auto_tune"):
        return None
    from .tune import load_tuned
    t = (load_tuned().get("profiles") or {}).get(profile_key(s["mode"]))
    return dict(t["use"]) if t and t.get("accepted") else None


def signal_filter(s: dict) -> float:
    t = s["tuned"] if "tuned" in s else tuned_for(s)
    return float((t or {}).get("min_signal", 0.0))


def profile_from(s: dict) -> RiskProfile:
    """The risk profile the bot actually uses, after your settings (and the
    auto-tuner's accepted settings, passed as s["tuned"] or read now)."""
    key = profile_key(s["mode"])
    p = PROFILES[key]
    t = s["tuned"] if "tuned" in s else tuned_for(s)
    if t:
        p = replace(p, stop_vol_mult=t["stop_vol_mult"], rebalance_band=t["rebalance_band"])
    c = s["custom"] if "custom" in s else custom_for(key)
    if c:  # your own numbers win over the tuner's
        p = replace(p, **{f: v for f, v in c.items() if f in EDITABLE})
    changes = {"daily_loss_limit": s["daily_max_loss"] / 100,
               "daily_profit_target": s["profit_target"] / 100}
    if s["risk_per_trade"] > 0:
        changes["risk_per_trade"] = s["risk_per_trade"] / 100
    if s["kill_switch"] > 0:
        changes["kill_switch_dd"] = s["kill_switch"] / 100
    return replace(p, **changes)


def explain(s: dict | None = None) -> str:
    s = s or load()
    prof = profile_from(s)
    out = ["Your bot settings (file: settings.toml)", ""]
    for k, (_, text, _) in SETTINGS.items():
        if (k.startswith("telegram") and s[k]) or k == "live_enabled":
            shown = ("ON" if s[k] else "off") if k == "live_enabled" else "(set)"
        else:
            shown = _toml_value(s[k])
        out.append(f"  {k} = {shown}")
        out.append(f"      {text}")
    out += ["", f"In practice, the {PROFILE_LABELS.get(prof.name, prof.name)} profile means: "
            f"{'futures' if prof.market == 'futures' else 'spot'}, "
            f"{'can short' if prof.allow_short else 'no short selling'}, "
            f"up to {prof.max_leverage:g}x leverage, risking {prof.risk_per_trade:.1%} of each coin's share per trade, "
            f"daily loss limit {prof.daily_loss_limit:.1%}, kill switch at -{prof.kill_switch_dd:.0%}."]
    return "\n".join(out)

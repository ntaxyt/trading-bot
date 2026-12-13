"""Read exchange API keys from a local .env file (never committed, never printed)."""
from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env(path: Path = ENV_FILE) -> dict:
    vals = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("BYBIT_API_KEY", "BYBIT_API_SECRET", "BYBIT_DEMO_API_KEY", "BYBIT_DEMO_API_SECRET"):
        if os.environ.get(k):
            vals[k] = os.environ[k]
    return vals


def _names(practice: bool) -> tuple[str, str]:
    return ("BYBIT_DEMO_API_KEY", "BYBIT_DEMO_API_SECRET") if practice else ("BYBIT_API_KEY", "BYBIT_API_SECRET")


def api_keys(practice: bool = False) -> tuple[str, str]:
    """The real-money key, or (practice=True) the fake-money key (Bybit demo trading or testnet)."""
    env = load_env()
    k, s = _names(practice)
    return env.get(k, ""), env.get(s, "")


def save_keys(key: str, secret: str, practice: bool = False, path: Path = ENV_FILE) -> None:
    """Store one key pair in .env, keeping the other pair and any other lines."""
    k, s = _names(practice)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [ln for ln in lines if ln.split("=", 1)[0].strip() not in (k, s)]
    lines += [f"{k}={key}", f"{s}={secret}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def mask(s: str) -> str:
    return (s[:3] + "..." + s[-2:]) if len(s) > 6 else "***"

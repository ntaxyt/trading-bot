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
    for k in ("BYBIT_API_KEY", "BYBIT_API_SECRET"):
        if os.environ.get(k):
            vals[k] = os.environ[k]
    return vals


def api_keys() -> tuple[str, str]:
    env = load_env()
    return env.get("BYBIT_API_KEY", ""), env.get("BYBIT_API_SECRET", "")


def mask(s: str) -> str:
    return (s[:3] + "..." + s[-2:]) if len(s) > 6 else "***"

"""Optional Telegram bot: get alerts on your phone and send commands.

Setup (5 minutes):
 1. In Telegram, message @BotFather, send /newbot, follow the steps. Copy the token.
 2. python -m tradingbot set telegram_token <the token>
 3. Start paper trading, then send /start to your new bot in Telegram.
    It replies with your chat id.
 4. python -m tradingbot set telegram_chat_id <that number>
Only messages from that chat id are obeyed.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

API = "https://api.telegram.org/bot{token}/{method}"

HELP = """Commands:
/status - balance and positions
/risk - full risk report
/settings - your settings explained
/pause - close all trades and stop
/resume - start trading again
/set daily_max_loss 3 - daily loss limit in %
/set profit_target 2 - daily profit target in % (0 = off)
/set mode safe - safe, balanced, aggressive or extreme
/help - this list"""


class Telegram:
    def __init__(self, token: str, chat_id: str = ""):
        self.token, self.chat_id = token.strip(), str(chat_id).strip()

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _call(self, method, **params):
        url = API.format(token=self.token, method=method)
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(url, data=data, timeout=20) as r:
            return json.loads(r.read().decode())

    def send(self, text: str, chat_id: str | None = None):
        cid = chat_id or self.chat_id
        if not (self.enabled and cid):
            return
        for i in range(0, len(text), 3900):  # Telegram message size limit
            try:
                self._call("sendMessage", chat_id=cid, text=text[i:i + 3900])
            except OSError as exc:
                print(f"(Telegram send failed: {exc})")

    def poll(self, offset: int):
        """Return (new_offset, [(chat_id, text), ...])."""
        try:
            r = self._call("getUpdates", offset=offset, timeout=0)
        except OSError:
            return offset, []
        msgs = []
        for u in r.get("result", []):
            offset = max(offset, u["update_id"] + 1)
            m = u.get("message") or {}
            if "text" in m:
                msgs.append((str(m["chat"]["id"]), m["text"].strip()))
        return offset, msgs


def parse_command(text: str):
    """'/set daily_max_loss 3' -> ('set', ['daily_max_loss', '3'])."""
    parts = text.strip().split()
    if not parts or not parts[0].startswith("/"):
        return None, []
    cmd = parts[0][1:].split("@")[0].lower()
    return cmd, parts[1:]

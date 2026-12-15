"""AI assistant: a chat inside the app that sees what the bot sees.

It explains, warns and can *suggest* trades. It can never place one: a
suggestion comes back as a card, and Nick decides with a tap (real money
still goes through the usual confirm + YES switch).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .secrets import ENV_FILE, load_env

MODEL = "claude-opus-5-5"
KEY_NAME = "ANTHROPIC_API_KEY"
MAX_TURNS = 40          # questions per chat before we ask for a fresh one
MAX_TOOL_ROUNDS = 3
# USD per million tokens (input, output, cache read, cache write) for MODEL.
PRICE = (4.0, 20.0, 0.20, 5.0)

SYSTEM = """You are the AI assistant inside Nick's personal crypto trading bot. The bot trades on Bybit: a 4-hour trend-following swing bot with four risk profiles (Conservative, Standard, Growth, Maximum Growth), a risk guard that scores every trade 0-100, simulated money by default, and real money only behind a YES switch.

Nick is a beginner in Greece. Answer in plain, short English: simple words, short sentences, the key number first. Use USDT, and euros when it helps. A little Wall Street energy is fine; hype is not.

Each of Nick's messages starts with a JSON snapshot of the bot at that moment: money mode, balance, risk profile and risk score, open trades and the trend votes per coin. Use only those facts. If something isn't in the snapshot, say you can't see it. Never invent prices, results or news.

You cannot place trades. When Nick asks for a trade idea, or one clearly fits, call suggest_trade: he sees it as a card and decides with a tap. Every buy needs a stop loss and a size that fits his risk profile and balance. Suggest at most two at a time, and say plainly when the best move is to wait.

You are not a licensed financial advisor. Say so in one short line when you suggest a trade or give a market view. Past results don't promise future ones."""

TOOLS = [{
    "name": "suggest_trade",
    "description": ("Show Nick one trade idea as a card he can approve or ignore. "
                    "This does not place the trade."),
    "strict": True,
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "coin": {"type": "string", "description": "Coin symbol, for example BTC"},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "usdt": {"type": "number", "description": "Buy: amount in USDT. Sell: 0"},
            "stop_pct": {"type": "number", "description": "Buy: stop loss % below the price, 0.5 to 50. Sell: 0"},
            "fraction": {"type": "number", "description": "Sell: share of the holding to sell, 0 to 1. Buy: 0"},
            "reason": {"type": "string", "description": "One or two plain sentences on why"},
        },
        "required": ["coin", "side", "usdt", "stop_pct", "fraction", "reason"],
    },
}]

TOOL_ACK = "Shown to Nick as a card. Nothing was placed; he decides."


class Assistant:
    def __init__(self, path: Path, env_file: Path = ENV_FILE):
        self.path, self.env_file = Path(path), Path(env_file)
        self.lock = threading.Lock()

    # ---------- key ----------
    def key(self) -> str:
        return load_env(self.env_file).get(KEY_NAME, "")

    def save_key(self, key: str) -> str:
        key = key.strip()
        if not key.startswith("sk-ant-"):
            raise ValueError("That doesn't look like a Claude API key. It starts with sk-ant-.")
        lines = self.env_file.read_text(encoding="utf-8").splitlines() if self.env_file.exists() else []
        lines = [ln for ln in lines if ln.split("=", 1)[0].strip() != KEY_NAME] + [f"{KEY_NAME}={key}"]
        self.env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            self.env_file.chmod(0o600)
        except OSError:
            pass
        return "✓ Claude key saved on this computer only."

    # ---------- chat store ----------
    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"messages": [], "shown": [], "usage": {"in": 0, "out": 0, "cache_r": 0, "cache_w": 0}}

    def _save(self, d: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        tmp.replace(self.path)

    def state(self) -> dict:
        d = self._load()
        u = d.get("usage", {})
        cost = (u.get("in", 0) * PRICE[0] + u.get("out", 0) * PRICE[1]
                + u.get("cache_r", 0) * PRICE[2] + u.get("cache_w", 0) * PRICE[3]) / 1e6
        return {"ready": bool(self.key()), "chat": d.get("shown", []), "cost_usd": round(cost, 3),
                "turns": sum(1 for m in d.get("shown", []) if m.get("who") == "you")}

    def reset(self) -> str:
        d = self._load()
        d["messages"], d["shown"] = [], []
        self._save(d)
        return "✓ New chat started."

    # ---------- ask ----------
    def ask(self, question: str, snapshot: dict, client=None) -> dict:
        question = (question or "").strip()
        if not question:
            raise ValueError("Type a question first.")
        if len(question) > 2000:
            raise ValueError("Keep the question under 2,000 characters.")
        if client is None:
            if not self.key():
                raise ValueError("Add your Claude API key in Settings → AI assistant first.")
            try:
                import anthropic
            except ImportError:
                raise ValueError("The AI part isn't installed yet. Update the app, then try again.") from None
            client = anthropic.Anthropic(api_key=self.key(), max_retries=2, timeout=120)
        with self.lock:
            d = self._load()
            if sum(1 for m in d["shown"] if m.get("who") == "you") >= MAX_TURNS:
                raise ValueError("This chat is full. Tap New chat to start a fresh one.")
            msgs = list(d["messages"])
            snap = json.dumps(snapshot, default=str, separators=(",", ":"))
            msgs.append({"role": "user", "content": [
                {"type": "text", "text": f"Bot snapshot {time.strftime('%Y-%m-%d %H:%M')}:\n{snap}"},
                {"type": "text", "text": question}]})
            reply, cards = [], []
            for _ in range(MAX_TOOL_ROUNDS):
                resp = self._call(client, msgs)
                u = getattr(resp, "usage", None)
                if u is not None:
                    d["usage"]["in"] += getattr(u, "input_tokens", 0) or 0
                    d["usage"]["out"] += getattr(u, "output_tokens", 0) or 0
                    d["usage"]["cache_r"] += getattr(u, "cache_read_input_tokens", 0) or 0
                    d["usage"]["cache_w"] += getattr(u, "cache_creation_input_tokens", 0) or 0
                if resp.stop_reason == "refusal":
                    msgs.pop()  # don't keep a refused turn in the history
                    self._save(d)
                    raise ValueError("The assistant can't help with that one. Try asking another way.")
                content = [b.model_dump(mode="json", exclude_none=True) for b in resp.content]
                msgs.append({"role": "assistant", "content": content})
                reply += [b["text"] for b in content if b.get("type") == "text" and b.get("text")]
                uses = [b for b in content if b.get("type") == "tool_use"]
                if resp.stop_reason != "tool_use" or not uses:
                    break
                results = []
                for b in uses:
                    card = _card(b.get("input"))
                    if card:
                        cards.append(card)
                    results.append({"type": "tool_result", "tool_use_id": b["id"],
                                    "content": TOOL_ACK if card else "Invalid suggestion: check coin, side and numbers.",
                                    **({} if card else {"is_error": True})})
                msgs.append({"role": "user", "content": results})
            else:
                reply.append("(I stopped here to keep the answer short. Ask me to go on.)")
            text = "\n\n".join(reply).strip() or "Done."
            now = time.time()
            d["messages"] = msgs
            d["shown"] += [{"who": "you", "text": question, "t": now},
                           {"who": "ai", "text": text, "cards": cards, "t": now}]
            self._save(d)
        return {"text": text, "cards": cards}

    def _call(self, client, msgs):
        try:
            import anthropic as A
        except ImportError:
            A = None
        try:
            return self._create(client, msgs)
        except Exception as exc:  # noqa: BLE001  (turn API errors into plain words)
            if A is None or not isinstance(exc, A.APIError):
                raise
            if isinstance(exc, A.AuthenticationError):
                raise ValueError("✕ Claude didn't accept the API key. Check it in Settings → AI assistant.") from None
            if isinstance(exc, A.PermissionDeniedError):
                raise ValueError("✕ That Claude key can't use this model. Check your Claude Console account.") from None
            if isinstance(exc, A.RateLimitError):
                raise ValueError("✕ Too many questions at once. Wait a minute and try again.") from None
            if isinstance(exc, A.APIConnectionError):
                raise ValueError("✕ Can't reach Claude. Check the internet connection.") from None
            if isinstance(exc, A.APIStatusError) and exc.status_code == 402:
                raise ValueError("✕ Your Claude account is out of credit. Top it up in the Claude Console.") from None
            raise ValueError(f"✕ Claude error: {str(exc)[:160]}") from None

    def _create(self, client, msgs):
        return client.beta.messages.create(
            model=MODEL, max_tokens=16000, system=SYSTEM, tools=TOOLS, messages=msgs,
            output_config={"effort": "medium"}, cache_control={"type": "ephemeral"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default")


def _card(inp) -> dict | None:
    """Turn a suggest_trade call into a card, or None if it doesn't make sense."""
    if not isinstance(inp, dict):
        return None
    coin = str(inp.get("coin", "")).upper().replace("USDT", "").strip()
    side = inp.get("side")
    if not coin.isalnum() or len(coin) > 15 or side not in ("buy", "sell"):
        return None
    try:
        usdt, stop, frac = float(inp.get("usdt") or 0), float(inp.get("stop_pct") or 0), float(inp.get("fraction") or 0)
    except (TypeError, ValueError):
        return None
    if side == "buy" and (usdt <= 0 or not 0.5 <= stop <= 50):
        return None
    if side == "sell" and not 0 < frac <= 1:
        return None
    return {"coin": coin, "side": side, "usdt": round(usdt, 2), "stop_pct": round(stop, 2),
            "fraction": round(frac, 4), "reason": str(inp.get("reason", ""))[:400]}

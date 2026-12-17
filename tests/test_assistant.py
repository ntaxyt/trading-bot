"""AI assistant: suggestions only, history kept valid, key stored locally."""
from types import SimpleNamespace as NS

import pytest

from tradingbot.assistant import TOOL_ACK, Assistant, _card


class Block:
    def __init__(self, **kw):
        self.kw = kw

    def model_dump(self, **_):
        return dict(self.kw)


class FakeClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        return self.replies.pop(0)


def resp(stop, *blocks):
    return NS(stop_reason=stop, content=[Block(**b) for b in blocks],
              usage=NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def make(tmp_path):
    return Assistant(tmp_path / "chat.json", env_file=tmp_path / ".env")


def test_card_rules():
    assert _card({"coin": "btcusdt", "side": "buy", "usdt": 50, "stop_pct": 5, "fraction": 0, "reason": "x"})["coin"] == "BTC"
    assert _card({"coin": "BTC", "side": "buy", "usdt": 50, "stop_pct": 0, "fraction": 0, "reason": ""}) is None  # no stop
    assert _card({"coin": "BTC", "side": "sell", "usdt": 0, "stop_pct": 0, "fraction": 1.5, "reason": ""}) is None
    assert _card({"coin": "B T C", "side": "buy", "usdt": 50, "stop_pct": 5, "fraction": 0, "reason": ""}) is None


def test_plain_answer(tmp_path):
    a = make(tmp_path)
    c = FakeClient([resp("end_turn", {"type": "text", "text": "All calm."})])
    r = a.ask("How is the bot?", {"money": "simulated"}, client=c)
    assert r == {"text": "All calm.", "cards": []}
    kw = c.calls[0]
    assert kw["model"] == "claude-opus-5-5" and "thinking" not in kw
    assert "simulated" in kw["messages"][0]["content"][0]["text"]
    st = a.state()
    assert st["turns"] == 1 and st["cost_usd"] > 0 and not st["ready"]


def test_suggestion_never_trades_and_history_stays_valid(tmp_path):
    a = make(tmp_path)
    c = FakeClient([
        resp("tool_use", {"type": "text", "text": "One idea:"},
             {"type": "tool_use", "id": "t1", "name": "suggest_trade",
              "input": {"coin": "ETH", "side": "buy", "usdt": 40, "stop_pct": 6, "fraction": 0, "reason": "Trend up."}}),
        resp("end_turn", {"type": "text", "text": "Your call."}),
    ])
    r = a.ask("Any trade?", {}, client=c)
    assert r["cards"][0]["coin"] == "ETH" and r["text"] == "One idea:\n\nYour call."
    sent = c.calls[1]["messages"]
    assert sent[2]["content"][0] == {"type": "tool_result", "tool_use_id": "t1", "content": TOOL_ACK}
    # Next question appends after the stored history (append-only).
    c2 = FakeClient([resp("end_turn", {"type": "text", "text": "ok"})])
    a.ask("Thanks", {}, client=c2)
    first = c.calls[1]["messages"]  # the stored history after turn 1 (4 messages)
    assert len(first) == 4 and first[-1] == {"role": "assistant", "content": [{"type": "text", "text": "Your call."}]}
    assert len(c2.calls[0]["messages"]) == 6 and c2.calls[0]["messages"][:4] == first


def test_refusal_is_not_stored(tmp_path):
    a = make(tmp_path)
    with pytest.raises(ValueError):
        a.ask("?", {}, client=FakeClient([resp("refusal")]))
    assert a.state()["chat"] == [] and a._load()["messages"] == []


def test_key_saved_locally(tmp_path):
    a = make(tmp_path)
    with pytest.raises(ValueError):
        a.save_key("nope")
    (tmp_path / ".env").write_text("BYBIT_API_KEY=k\n")
    a.save_key("sk-ant-test")
    assert a.key() == "sk-ant-test" and "BYBIT_API_KEY=k" in (tmp_path / ".env").read_text()
    assert a.reset().startswith("✓")

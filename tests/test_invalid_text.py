"""act 参数校验失败的说明:哪一个操作的哪个字段、怎么改,不回显整份输入(API 模式与 MCP 共用)。"""

import asyncio

import pytest
from pydantic import ValidationError

from cwagent.brain.screen_agent import ActInput, invalid_text


def explain(raw):
    with pytest.raises(ValidationError) as e:
        ActInput.model_validate(raw)
    return invalid_text(e.value, raw)


def test_field_errors_name_the_action_and_field():
    raw = {"analysis": "x", "actions": [
        {"type": "buy", "slot": 9, "reason": "r"},
        {"type": "move", "zone": "top", "index": 1, "to_zone": "back", "to_index": 2, "reason": "r"},
        {"type": "sell", "zone": "bench", "index": "二", "reason": "r"}]}
    text = explain(raw)
    assert "第 1 个操作(buy)的 slot:不能大于 5(收到 9)" in text
    assert "第 2 个操作(move)的 zone:只能是 front / back / bench / aha(收到 'top')" in text
    assert "第 3 个操作(sell)的 index:要填整数(收到 '二')" in text
    assert "input_value" not in text and "http" not in text and "Value error" not in text


def test_model_rules_and_missing_fields():
    assert explain({"actions": []}) == "analysis:缺少这一项;actions:至少 1 项"
    assert explain({"analysis": "x", "actions": [{"type": "move", "zone": "front", "reason": "r"}]}) == \
        "第 1 个操作(move):move 操作缺少 index, to_zone, to_index"
    raw = {"analysis": "x", "actions": [{"type": "roll", "reason": "r", "targets": [{"stars": 2}]}]}
    assert explain(raw) == "第 1 个操作(roll)的 targets.1.name:缺少这一项"


def test_long_inputs_are_not_echoed():
    raw = {"analysis": "x", "actions": [{"type": "click_text", "text": 1234567890 * 10**30, "reason": "r"}]}
    assert "收到" not in explain(raw)


def test_mcp_act_reports_the_same_short_text(monkeypatch):
    from cwagent.server import mcp

    class Player:
        def status(self):
            return {"run_id": None}

    with pytest.raises(mcp.ToolError) as e:
        asyncio.run(mcp.Tools(Player()).act({"turn": 3, "analysis": "x",
                                              "actions": [{"type": "buy", "slot": 9, "reason": "r"}]}, 1))
    message = str(e.value)
    assert message.startswith("act 参数不对,没有执行:第 1 个操作(buy)的 slot:不能大于 5(收到 9)")
    assert "input_value" not in message

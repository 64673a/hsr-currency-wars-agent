"""issue #5:标号与坐标冲突时,内部构造、JSON 模式和 MCP 都应拒绝整条操作。"""

import asyncio
import json
from contextlib import closing

import httpx
import pytest
from pydantic import ValidationError

from cwagent.brain import screen_agent
from cwagent.brain.screen_agent import Action, ScreenAgent
from cwagent.config import ModelEndpoint
from cwagent.device import RecordingDevice
from cwagent.llm import complete
from cwagent.llm.external import ExternalBridge
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.server import mcp
from tests.test_episode import FakeIndex
from tests.test_loop import FakeOcr, Sim


@pytest.fixture(params=[
    pytest.param({"type": "click"}, id="click"),
    pytest.param({"type": "inspect", "mode": "click"}, id="inspect"),
    pytest.param({"type": "drag", "x2": .8, "y2": .6}, id="drag"),
    pytest.param({"type": "scroll", "notches": -2}, id="scroll"),
])
def conflict(request):
    return {**request.param, "mark": 1, "x": .2, "y": .3, "reason": "按坐标操作"}


def test_internal_action_rejects_conflicting_target(conflict):
    with pytest.raises(ValidationError, match="mark"):
        Action(**conflict)


def test_mcp_rejects_conflicting_target_before_answer(monkeypatch, conflict):
    def unexpected(payload, *, turn):
        pytest.fail(f"冲突操作进入了外部信箱: {payload['actions']}")

    bridge = ExternalBridge()
    monkeypatch.setattr(bridge, "answer", unexpected)
    monkeypatch.setattr(mcp, "BRIDGE", bridge)
    with pytest.raises(mcp.ToolError, match="mark"):
        asyncio.run(mcp.Tools(object()).act({"turn": 1, "analysis": "观察", "actions": [conflict]}, 1))


def test_json_mode_never_sends_input_for_conflicting_target(tmp_path, monkeypatch, conflict):
    """让接口每次都返回同一个错误操作。标号 1 在 (.5, .1),与提交的 (.2, .3) 不同。"""
    reply = json.dumps({"tool": "act", "arguments": {"analysis": "观察", "actions": [conflict]}})

    def respond(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    sim = Sim({"supply": [("补给阶段", .5, .1)]}, "supply", lambda *_: None)
    device = RecordingDevice(sim)   # 同时记录滚轮落点
    endpoint = ModelEndpoint(name="m", format="openai", base_url="https://test", tool_mode="json")
    brain = ScreenAgent(endpoint, FakeIndex(), [], "规则")
    with httpx.Client(transport=httpx.MockTransport(respond)) as http, closing(Trace(tmp_path / "run")) as trace:
        def ask(profile, system, messages, tools, **kwargs):
            return complete(profile, system, messages, tools, http=http)

        monkeypatch.setattr(screen_agent, "complete", ask)
        monkeypatch.setattr("cwagent.orchestrator.loop.time.sleep", lambda _: None)
        runner = Runner(device, brain, trace, ocr=FakeOcr(sim), settle=False)
        runner.step(1)
    assert device.actions == []
    record = json.loads((trace.root / "steps.jsonl").read_text(encoding="utf-8"))
    assert "mark" in record["decision"]["error"]

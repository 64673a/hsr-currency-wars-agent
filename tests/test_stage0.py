"""阶段 0 验证:用量归一化、子请求记录、离线回放 lookup 与注入改动、use_memories + mark_injected。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from cwagent.brain.screen_agent import ACT_TOOL, LOOKUP_TOOL, Episode, ScreenAgent
from cwagent.config import AppConfig, ModelEndpoint, ModelProfile, ProviderConfig
from cwagent.llm.anthropic_format import parse_response as parse_anthropic
from cwagent.llm.base import ImageInput, LLMResponse, Message, ToolCall, Usage
from cwagent.llm.openai_format import parse_response as parse_openai
from cwagent.memory.models import Memory, Triggers
from cwagent.memory.store import MemoryStore
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.replay import report
from cwagent.replay.runner import replay


def test_usage_normalization_both_formats():
    a = parse_anthropic({
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": 50, "output_tokens": 12,
                  "cache_read_input_tokens": 400, "cache_creation_input_tokens": 100},
    })
    assert a.usage.input_tokens == 550
    assert a.usage.uncached_input_tokens == 50
    assert a.usage.cache_read_tokens == 400
    assert a.usage.cache_write_tokens == 100

    o = parse_openai({
        "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
        "usage": {"prompt_tokens": 550, "completion_tokens": 12,
                  "prompt_tokens_details": {"cached_tokens": 400}},
    })
    assert o.usage.input_tokens == 550
    assert o.usage.uncached_input_tokens == 150
    assert o.usage.cache_read_tokens == 400
    assert o.usage.cache_write_tokens == 0


def test_report_total_input_compat_old_anthropic(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    steps = [
        # 新格式(带 uncached_input_tokens)
        {"step": 1, "node": "1-1", "screen": "prepare", "decision": {
            "usage": {"input_tokens": 1000, "uncached_input_tokens": 200, "cache_read_tokens": 800, "cache_write_tokens": 0}}},
        # 旧 Anthropic 格式(input_tokens 只记了未缓存部分)
        {"step": 2, "node": "1-1", "screen": "prepare", "decision": {
            "usage": {"input_tokens": 100, "cache_read_tokens": 900, "cache_write_tokens": 50}}},
    ]
    (run / "steps.jsonl").write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    (run / "meta.json").write_text(json.dumps({"profile": "claude"}), encoding="utf-8")
    rows = report.node_rows(steps)
    assert rows[0].tokens == 1000 + 1050
    md = report.render(run)
    assert "输入 2050 token" in md


def test_subrequests_recorded_with_lookup_retry_and_extra_prompt(tmp_path, monkeypatch):
    ep_profile = ModelEndpoint(name="ds", format="openai", base_url="http://x/v1", model="m",
                               extra_prompt="请用中文思考。")
    idx = SimpleNamespace(link=lambda texts: [], get=lambda name: [], mentions=lambda text: [])
    agent = ScreenAgent(ep_profile, idx, [], "规则内容")
    agent.lookup_handler = lambda what, query: f"查到 {what}:{query}"
    ep = Episode(id=1, key=("prepare", "1-1"), screen="prepare", node="1-1", role="tactical", max_turns=4)
    ep.images = [ImageInput.from_pil(Image.new("RGB", (40, 30), "white"))]

    replies = iter([
        LLMResponse(
            tool_calls=[ToolCall(id="c1", name="lookup", arguments={"what": "guide", "query": "G1"})],
            usage=Usage(input_tokens=100, uncached_input_tokens=100, output_tokens=10),
            attempts=2, latency_s=0.5,
        ),
        LLMResponse(
            tool_calls=[ToolCall(id="c2", name="act", arguments={"analysis": "bad", "actions": []})],
            usage=Usage(input_tokens=150, uncached_input_tokens=50, cache_read_tokens=100, output_tokens=15),
            attempts=1, latency_s=0.4,
        ),
        LLMResponse(
            tool_calls=[ToolCall(id="c3", name="act", arguments={
                "analysis": "ok", "actions": [{"type": "ready", "reason": "go"}]})],
            usage=Usage(input_tokens=180, uncached_input_tokens=80, cache_read_tokens=100, output_tokens=20),
            attempts=1, latency_s=0.6,
        ),
    ])
    monkeypatch.setattr("cwagent.brain.screen_agent.complete", lambda *a, **kw: next(replies))

    d = agent.decide(ep, "开场")
    assert not d.error
    assert d.requests == 3
    assert d.usage.input_tokens == 430
    assert d.usage.cache_read_tokens == 200
    assert [r["kind"] for r in ep.request_records] == ["lookup", "retry_invalid", "act"]
    assert ep.request_records[0]["attempts"] == 2
    assert ep.request_records[0]["system"].endswith("请用中文思考。")
    assert [t["name"] for t in ep.request_records[0]["tools"]] == [ACT_TOOL.name, LOOKUP_TOOL.name]

    trace = Trace(tmp_path / "run")
    rel = trace.request(1, ep.request_records[-1]["system"], ep.request_records[-1]["messages"],
                        tools=ep.request_records[-1]["tools"], subrequests=ep.request_records)
    saved = json.loads((tmp_path / "run" / rel).read_text(encoding="utf-8"))
    assert saved["system"].endswith("请用中文思考。")
    assert len(saved["tools"]) == 2
    assert [s["kind"] for s in saved["subrequests"]] == ["lookup", "retry_invalid", "act"]
    assert saved["subrequests"][0]["attempts"] == 2


def test_replay_supports_lookup_and_transform(tmp_path, monkeypatch):
    run = tmp_path / "run"
    trace = Trace(run)
    img = ImageInput.from_pil(Image.new("RGB", (40, 30), "white"))
    req_rel = trace.request(5, "旧系统提示", [Message(role="user", content="旧局面", images=[img])])
    trace.write({
        "step": 5, "request": req_rel, "decision": {
            "lookups": [{"what": "guide", "query": "G1", "result": "历史保存的 G1 攻略"}],
        },
    })
    trace.close()

    seen_calls = []
    replies = iter([
        LLMResponse(
            tool_calls=[
                ToolCall(id="l1", name="lookup", arguments={"what": "guide", "query": "G1"}),
                ToolCall(id="l2", name="lookup", arguments={"what": "recipe", "query": "星航履"}),
            ],
            usage=Usage(input_tokens=200, uncached_input_tokens=200, output_tokens=20),
        ),
        LLMResponse(
            tool_calls=[ToolCall(id="a1", name="act", arguments={
                "analysis": "买", "actions": [{"type": "buy", "slot": 1, "reason": "r"}]})],
            usage=Usage(input_tokens=300, uncached_input_tokens=100, cache_read_tokens=200, output_tokens=30),
        ),
    ])

    def fake_complete(endpoint, system, messages, tools=None, **kw):
        seen_calls.append((system, list(messages), [t.name for t in (tools or [])]))
        return next(replies)

    monkeypatch.setattr("cwagent.replay.runner.complete", fake_complete)
    endpoint = ModelEndpoint(name="m1", format="openai", base_url="http://x/v1", model="m")
    out = replay(
        run, endpoint,
        lookup_mode="saved_or_live",
        lookup_handler=lambda w, q: f"实时知识库:{w}:{q}",
        system_override="新系统提示",
        transform=lambda step, sys_p, msgs: (sys_p, [msgs[0].model_copy(update={"content": "新局面"})]),
        out_tag="expA",
    )
    assert out.name == "m1-expA.jsonl"
    assert seen_calls[0][0] == "新系统提示"
    assert seen_calls[0][1][0].content == "新局面"
    assert seen_calls[0][2] == [ACT_TOOL.name, LOOKUP_TOOL.name]

    row = json.loads(out.read_text(encoding="utf-8").strip())
    assert row["requests"] == 2
    assert row["usage"]["input_tokens"] == 500
    assert row["lookups"] == [
        {"what": "guide", "query": "G1", "source": "saved", "result": "历史保存的 G1 攻略"},
        {"what": "recipe", "query": "星航履", "source": "live", "result": "实时知识库:recipe:星航履"},
    ]


def test_use_memories_and_mark_injected(tmp_path):
    pub = tmp_path / "memories.yaml"
    loc = tmp_path / "memory.sqlite"
    store = MemoryStore(public_path=pub, local_path=loc)
    m = Memory(id="m-test-1", kind="打法", title="测试记忆", content="正文",
               triggers=Triggers(screens=["prepare"]), status="approved", confidence="high")
    store.add(m)

    idx = SimpleNamespace(link=lambda texts: [], get=lambda name: [], mentions=lambda text: [])
    # 开启记忆
    agent_on = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [x for x, _ in store.all()], "规则")
    ep = Episode(id=1, key=("prepare", "1-1"), screen="prepare", node="1-1", role="tactical", max_turns=4)
    _, recalled = agent_on.opening(ep, [], ledger="历史")
    assert ep.recalled_ids == ["m-test-1"] and len(recalled) == 1
    store.mark_injected(ep.recalled_ids)
    assert store.get("m-test-1").stats.injected == 1

    # 关闭记忆(use_memories=False → 传空列表)
    cfg = AppConfig(
        providers=[ProviderConfig(name="p", format="openai", base_url="http://x/v1")],
        models=[ModelProfile(name="m", provider="p", model="m")],
    )
    assert cfg.agent.use_memories is True
    cfg.agent.use_memories = False
    agent_off = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "规则")
    ep2 = Episode(id=2, key=("prepare", "1-1"), screen="prepare", node="1-1", role="tactical", max_turns=4)
    _, recalled2 = agent_off.opening(ep2, [], ledger="历史")
    assert ep2.recalled_ids == [] and recalled2 == []

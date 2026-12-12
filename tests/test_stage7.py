"""阶段 7 验证:面板打断交接、MCP rules 生命周期与指定攻略一致性、render_delta 更正事实与去重、MCP 调用记录。"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

from cwagent.brain.ledger import RunLedger
from cwagent.brain.screen_agent import Episode
from cwagent.llm.external import BRIDGE, ExternalBridge
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.server.mcp import Tools


def test_7_1_panel_interrupt_preserves_handoff_and_drops_predicted_summary(tmp_path):
    r = Runner(None, SimpleNamespace(), Trace(tmp_path / "run"), ocr=object(), log=lambda _: None, settle=False)
    ep = Episode(id=1, key=("prepare", "1-5"), screen="prepare", node="1-5", role="tactical", max_turns=4)
    ep.done = ["买商店第 1 格", "备战席1号 → 前台2号"]
    ep.summary = "凑成 4 连击并出战"  # 模型执行前写的预测
    r.episode = ep
    r._results = ["买商店第 1 格", "备战席1号 → 前台2号", "出战:被开拓商店挡住,未执行"]

    r.close_episode(interrupted_by="rail_shop")
    # 短交接保留了上一批真实回执
    assert "上一批操作交接" in r._handoff
    assert "被开拓商店挡住" in r._handoff
    assert "不再自动继续" in r._handoff
    # 本局经历没有把执行前的预测 summary 当结果
    assert r.ledger.history
    assert "凑成 4 连击并出战" not in r.ledger.history[-1]
    assert "被面板打断" in r.ledger.history[-1]


def test_7_2_bridge_clears_system_and_start_run_warns_guide_change(monkeypatch):
    b = ExternalBridge()
    b.system = "上一局残留的系统提示词"
    b.begin(threading.Event())
    assert b.system == ""
    b.system = "本局系统提示词"
    b.end("settlement")
    assert b.system == ""

    # rules 之后网页改了指定攻略,start_run 应在首条返回里提示
    saved_guide = {"guide": None}

    class FakePrefs:
        def get(self):
            return {"record": False, "guide": saved_guide["guide"]}

    class FakePlayer:
        def start(self, **kw):
            pass

        def status(self):
            return {"running": False, "agent": {"active": False, "ended": None}, "log": []}

    tools = Tools(FakePlayer(), FakePrefs())
    monkeypatch.setattr("cwagent.server.mcp._rules_text", lambda prefs=None: "规则正文")
    monkeypatch.setattr("cwagent.orchestrator.session.find_guide", lambda g, _=None: SimpleNamespace(code=g, title="测试"))

    async def fake_take(wait):
        return "【第 1 轮 · 新回合】\n画面"

    monkeypatch.setattr(tools, "_take", fake_take)
    asyncio.run(tools.rules({}, 10.0))
    saved_guide["guide"] = "G3"
    out = asyncio.run(tools.start_run({}, 10.0))
    assert "本局指定攻略为「G3」" in out and "与之前调用 rules 时" in out


def test_7_3_render_delta_emits_updated_facts_and_skips_fact_described():
    book = RunLedger(difficulty="A8-20")
    book.add_fact("本局首领:史瓦罗", replace_prefix="本局首领:")
    book.add_fact("投资策略 公司严选(1-3 拿到):棱彩投资策略。开 4 费商店")
    book.add_entry("公司严选", "- [投资策略] 公司严选:棱彩投资策略。开 4 费商店")
    book.add_entry("花火", "- [角色] 花火:4费 后台")
    book.relevant = ["公司严选", "花火"]

    first = book.render_delta()
    assert "本局首领:史瓦罗" in first
    assert "花火" in first
    assert "## 新条目说明\n- [投资策略] 公司严选" not in first  # 整局事实里已带全文,不再重复发

    # 原位更正已经发过的事实
    book.add_fact("本局首领:史瓦罗、可可利亚", replace_prefix="本局首领:")
    second = book.render_delta()
    assert "## 更正已知事实" in second and "本局首领:史瓦罗、可可利亚" in second
    assert "## 更正已知事实" not in book.render_delta()  # 发完即清


def test_7_4_mcp_records_rules_snapshot_lookup_calls(monkeypatch):
    BRIDGE.begin(threading.Event())
    try:
        class FakePlayer:
            def lookup(self, what, query):
                return f"结果:{what}:{query}"

        tools = Tools(FakePlayer())
        monkeypatch.setattr("cwagent.server.mcp._rules_text", lambda prefs=None: "规则正文")
        asyncio.run(tools.rules({}, 10.0))
        asyncio.run(tools.snapshot({}, 10.0))
        asyncio.run(tools.lookup({"what": "guide", "query": "G1"}, 10.0))
        calls = BRIDGE.drain_calls()
        assert [c["tool"] for c in calls] == ["rules", "snapshot", "lookup"]
        assert all(c["chars"] > 0 and "ts" in c for c in calls)
        assert calls[2]["what"] == "guide" and calls[2]["query"] == "G1"
        assert BRIDGE.drain_calls() == []
    finally:
        BRIDGE.end("stopped")

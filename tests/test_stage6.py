"""阶段 6 验证:通用经验进系统提示词、收窄触发、去掉 M 编号、遭遇难度单拆、备战席清理、MCP 经验增量交付。"""

from __future__ import annotations

from types import SimpleNamespace

from cwagent.brain.ledger import RunLedger
from cwagent.brain.screen_agent import Episode, ScreenAgent, is_generic_memory, system_prompt
from cwagent.config import ModelEndpoint
from cwagent.memory import Cues, MemoryStore, recall


def test_6_1_to_6_5_public_memories_structure_and_triggers(tmp_path):
    memories = MemoryStore(local_path=tmp_path / "m.sqlite").public()
    by_id = {m.id: m for m in memories}

    # 6 条常规打法成为通用经验(无触发条件)
    generic_ids = {
        "m-20261116-support-over-dps",
        "m-20261116-front-full",
        "m-20261120-early-transition",
        "m-20261120-econ-roll-tempo",
        "m-20261120-flex-supports-and-survival",
        "m-20261212-bench-cleanup",
    }
    for gid in generic_ids:
        assert gid in by_id and is_generic_memory(by_id[gid]), f"{gid} 应是通用经验"

    # 6.1 经济节奏点明无连败奖励且不再混入遭遇难度;遭遇难度独立按 encounter 触发
    econ = by_id["m-20261120-econ-roll-tempo"]
    assert "没有连败奖励" in econ.content and "遭遇节点" not in econ.content
    enc = by_id["m-20261213-encounter-difficulty"]
    assert "encounter_choice" in enc.triggers.screens and "encounter" in enc.triggers.nodes

    # 6.2 M9/M25 含换人提示;6.7 备战席清理含提前存高费核心提示
    assert "换成更强的角色" in by_id["m-20261116-front-full"].content
    assert "替换场上贡献最小的角色" in by_id["m-20261120-flex-supports-and-survival"].content
    assert "高费主 C" in by_id["m-20261212-bench-cleanup"].content

    # 6.3 装备经验只按装备名触发,不按常见角色名触发;开拓商店只按 rail_shop 界面触发
    assert by_id["m-20261120-boots-on-backline"].triggers.entities == ["反重力皮靴"]
    assert "花火" not in by_id["m-20261120-key-equip-bindings"].triggers.entities
    assert by_id["m-20261118-rail-shop-refresh"].triggers.entities == []
    assert by_id["m-20261118-rail-shop-refresh"].triggers.screens == ["rail_shop"]

    # 常见角色单独出现不触发 M22/M23;普通 prepare 界面不再每回合注入 7~9 条经验
    plain_prep = recall(memories, Cues(entities={"花火", "刻律德菈", "星期日"}, nodes={"battle"},
                                       screen="prepare", layer="战术", plane=1), include_generic=False)
    assert plain_prep == []

    # 系统提示词包含通用经验、无经验目录、无 M1/M17 编号;关闭记忆时通用经验节消失
    sys_on, _ = system_prompt("规则", memories)
    assert "## 通用经验" in sys_on and "备战席上用不到的角色及时卖掉" in sys_on
    assert "## 经验目录" not in sys_on and "- M1 " not in sys_on and "M17" not in sys_on
    sys_off, _ = system_prompt("规则", [])
    assert "## 通用经验" not in sys_off and "备战席上用不到的角色及时卖掉" not in sys_off


def test_6_6_mcp_lessons_delta_sends_only_add_remove():
    book = RunLedger()
    book.add_lesson("a", "- [打法] 经验A\n  正文A")
    book.add_lesson("b", "- [打法] 经验B\n  正文B")
    book.add_lesson("c", "- [打法] 经验C\n  正文C")

    # 首次:a、b 适用 → 发 a、b 原文
    book.active = ["a", "b"]
    d1 = book.render_delta()
    assert "正文A" in d1 and "正文B" in d1

    # 仅新增 c,a 和 b 没变 → 只发 c 原文,不重发 a、b!
    book.active = ["a", "b", "c"]
    d2 = book.render_delta()
    assert "正文C" in d2 and "经验A" not in d2 and "经验B" not in d2

    # 移除 b → 只报 b 不再适用,不重发 a、c!
    book.active = ["a", "c"]
    d3 = book.render_delta()
    assert "不再适用:[打法] 经验B" in d3 and "经验A" not in d3 and "经验C" not in d3

    # b 再次适用 → 发标题加「再次适用,原文之前给过」,不重贴正文B
    book.active = ["a", "c", "b"]
    d4 = book.render_delta()
    assert "经验B" in d4 and "原文之前给过" in d4 and "正文B" not in d4 and "经验A" not in d4

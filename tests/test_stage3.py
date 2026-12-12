"""阶段 3 验证:文案统一与移除提示词里的 lookup 次数上限(程序内部保留 10 次)。"""

from __future__ import annotations

from pathlib import Path

from cwagent.brain.screen_agent import ACT_TOOL, LOOKUP_TOOL, LOOKUPS, system_prompt


def test_stage3_prompt_and_tool_consistency():
    assert LOOKUPS == 10
    sys_text, _ = system_prompt("规则正文", [])
    # 不再向模型暴露 lookup 次数上限
    assert "最多查" not in sys_text and "{lookups}" not in sys_text
    assert "最多" not in LOOKUP_TOOL.description or "最多 5 篇" in LOOKUP_TOOL.description
    assert "10 次" not in LOOKUP_TOOL.description and "8 次" not in LOOKUP_TOOL.description

    # 开场块顺序:本局经历在整局已知事实之前;不再提「界面文字和坐标」;说明 MCP 增量块
    assert sys_text.index("- 本局经历:") < sys_text.index("- 整局已知事实:")
    assert "界面文字和坐标" not in sys_text
    assert "新增经历" in sys_text and "snapshot" in sys_text

    # summary/run_notes 字数统一 200/800
    assert "不超过 200 字" in sys_text and "不超过 800 字" in sys_text
    assert "150" not in ACT_TOOL.parameters["properties"]["summary"]["description"]
    assert "200" in ACT_TOOL.parameters["properties"]["summary"]["description"]
    assert "800" in ACT_TOOL.parameters["properties"]["run_notes"]["description"]

    # guide 不再用「攻略参考」旧叫法;notes 明确只记跨局规律
    guide_desc = ACT_TOOL.parameters["properties"]["guide"]["description"]
    assert "攻略参考" not in guide_desc and "攻略目录" in guide_desc and "无" in guide_desc
    notes_desc = ACT_TOOL.parameters["properties"]["notes"]["description"]
    assert "跨局" in notes_desc and "run_notes" in notes_desc

    # zoom/inspect/recheck 单独提交写进工具定义
    actions_desc = ACT_TOOL.parameters["properties"]["actions"]["description"]
    type_desc = ACT_TOOL.parameters["properties"]["actions"]["items"]["properties"]["type"]["description"]
    assert "单独提交" in actions_desc and "单独提交" in type_desc

    # Codex skill 不再写死默认 A8-1
    codex_skill = Path("integrations/codex/skills/cwagent-play/SKILL.md").read_text(encoding="utf-8")
    assert "默认标准博弈 A8-1" not in codex_skill and "不填 difficulty" in codex_skill

import pytest


def test_old_session_cannot_take_over_a_new_run():
    """带了 run_id 的 wait / act / stop_run:现在进行的不是那一局时不取局面、不交回答、不停(设计文档 8.2)。"""
    import asyncio

    from cwagent.llm.external import BRIDGE
    from cwagent.server import mcp
    from cwagent.server.mcp import Tools, _turn_text

    class Player:
        running = True

        def status(self):
            return {"running": True, "run_id": "20261217-120000_外部-agent", "profile": "外部 agent",
                    "agent": BRIDGE.status()}

        def stop(self, mode="now"):
            raise AssertionError("不该停")

    tools = Tools(Player())
    old = {"run_id": "20261217-100000_外部-agent"}
    assert "【对局已更换】" in asyncio.run(tools.wait(old, 1))
    with pytest.raises(mcp.ToolError, match="对局已更换"):
        asyncio.run(tools.act({**old, "analysis": "x", "actions": []}, 1))
    assert asyncio.run(tools.stop_run(old, 1)).startswith("没有停止")
    # 新回合开头带对局编号,回合内的后续轮不重复
    from cwagent.llm.external import Turn
    assert "对局 20261217-120000_外部-agent" in _turn_text(Turn(5, "局面", True), "20261217-120000_外部-agent")
    assert "对局" not in _turn_text(Turn(6, "局面", False), "20261217-120000_外部-agent").split("\n")[0]

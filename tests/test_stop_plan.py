"""停止预约:出战前、本场结算后、本面首领结算后(设计文档 7.1)。"""

import threading

import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action
from cwagent.capture import Frame
from cwagent.orchestrator.loop import Runner, RunOptions, Trace
from cwagent.orchestrator.prepare import READY_BUTTON, PrepareExecutor
from cwagent.orchestrator.stop_plan import StopPlan
from cwagent.vision.annotate import Mark
from cwagent.vision.ocr import TextBox
from tests.test_battle_result import LOSS_RESULT
from tests.test_loop import FakeBrain, FakeOcr, Sim


def test_schedule_reach_and_cancel():
    plan = StopPlan()
    assert not plan.reach("battle") and plan.describe() is None
    plan.schedule("battle")
    assert plan.describe() == "已预约本场结算后停止"
    assert not plan.reach("prepare") and not plan.is_set()      # 出战前不是预约的时机
    assert plan.reach("battle") and plan.is_set()
    assert plan.describe() == "按预约在本场结算后停止"
    with pytest.raises(ValueError):
        plan.schedule("cancel")                                    # 已经停了,不能再改
    plan2 = StopPlan()
    plan2.schedule("prepare")
    plan2.schedule("cancel")
    assert plan2.mode is None and not plan2.reach("prepare")
    with pytest.raises(ValueError):
        plan2.schedule("tomorrow")
    plan2.schedule("now")
    assert plan2.is_set() and plan2.reached is None


def test_plane_stops_after_the_boss_or_when_the_plane_changes():
    plan = StopPlan()
    plan.schedule("plane")
    assert not plan.reach("battle") and not plan.reach("battle", boss=False)
    assert plan.reach("battle", boss=True) and plan.reached == "plane"
    # 没认出首领那场:进了下一个位面就停
    plan = StopPlan()
    plan.schedule("plane")
    assert not plan.reach_plane("1") and not plan.reach_plane("1")
    assert plan.reach_plane("2") and plan.is_set()


def _runner(tmp_path, sim=None, **kw):
    sim = sim or Sim({"x": []}, "x", lambda *_: None)
    return Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda _: None, settle=False, **kw)


def test_node_result_stays_on_the_page_when_the_stop_is_due(tmp_path):
    r = _runner(tmp_path)
    r._node = "1-4"
    r._stop = StopPlan()
    r._stop.schedule("battle")
    record = {"step": 9}
    assert r.reflex("node_result", None, LOSS_RESULT, record, set()) == []
    assert record["note"] == "按预约在本场结算后停止" and r._stop.is_set()


def test_plane_stop_waits_for_the_boss_result(tmp_path):
    r = _runner(tmp_path)
    r._node = "1-8"
    r.ledger.node_kinds.update({"1-8": {"battle"}, "1-9": {"boss"}})
    r._stop = StopPlan()
    r._stop.schedule("plane")
    actions = r.reflex("node_result", None, LOSS_RESULT, {"step": 1}, set())
    assert actions[0].text == "继续挑战" and not r._stop.is_set()
    r._node = "1-9"
    r._battle_pending = None
    assert r.reflex("node_result", None, LOSS_RESULT, {"step": 2}, set()) == [] and r._stop.reached == "plane"


def test_full_run_ends_as_stopped_without_clicking_continue(tmp_path):
    pages = {"result": [("挑战成功", 0.5, 0.2), ("获得金币总览", 0.5, 0.4), ("继续挑战", 0.8, 0.9)]}
    sim = Sim(pages, "result", lambda *_: None)
    r = _runner(tmp_path, sim)
    plan = StopPlan()
    plan.schedule("battle")
    assert r.run(RunOptions(max_steps=3, stop=plan)) == "stopped"
    assert sim.actions == []


class Dev:
    def __init__(self):
        self.clicks = []

    def grab(self):
        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    def click(self, x, y, **k):
        self.clicks.append((x, y))


def test_ready_does_not_click_deploy_when_stop_is_due_before_deploying():
    dev = Dev()
    ex = PrepareExecutor(dev, lambda image, region=None: [], raw=lambda a, b: "", sleep=lambda s: None)
    plan = StopPlan()
    plan.schedule("prepare")
    ex.before_deploy = lambda: plan.describe() if plan.reach("prepare") else None
    out = ex.run([Action(type="ready")], [], None, final=True)
    assert READY_BUTTON not in dev.clicks and not out.ready
    assert out.results == ["出战:没有出战,按预约在出战前停止"] and plan.is_set()


def test_click_type_actions_cannot_press_deploy_on_the_prepare_screen(tmp_path):
    """出战只走 ready:用 click / click_text / inspect 点「出战」会绕过出战前的晶矿、人数和停止预约检查。"""
    r = _runner(tmp_path)
    clicks = []
    r.device.click = lambda x, y, **k: clicks.append((x, y))
    r._last_screen = "prepare"
    deploy = TextBox("出战", 0.946, 0.694, 0.04, 0.03, 0.9)
    pick = TextBox("选择主角", 0.5, 0.5, 0.05, 0.03, 0.9)
    r._vision_marks = {3: Mark(3, 0.946, 0.694, "出战"), 4: Mark(4, 0.5, 0.5, "选择主角")}
    for a in (Action(type="click_text", text="出战"), Action(type="click", mark=3),
              Action(type="click", x=0.946, y=0.694), Action(type="inspect", mark=3, mode="click"),
              Action(type="inspect", x=0.946, y=0.694, mode="click")):
        assert "出战用 ready" in r._raw(a, [deploy, pick])
    assert clicks == []
    r._raw(Action(type="click_text", text="选择主角"), [deploy, pick])
    r._raw(Action(type="click", mark=4), [deploy, pick])
    assert clicks == [(0.5, 0.5), (0.5, 0.5)]
    r._last_screen = "other"           # 别的界面上的「出战」(如开局)照常点
    r._raw(Action(type="click_text", text="出战"), [deploy])
    assert clicks[-1] == (0.946, 0.694)


def test_web_and_mcp_can_schedule_and_cancel(tmp_path, monkeypatch):
    import asyncio

    from cwagent.server import mcp
    from cwagent.server.runs import PlayController

    class Store:
        def load(self):
            from cwagent.config import AppConfig
            return AppConfig()

    class Runs:
        def list(self):
            return []

    player = PlayController(Store(), Runs(), device_factory=None)
    with pytest.raises(ValueError, match="没有对局"):
        player.stop("battle")
    monkeypatch.setattr(PlayController, "running", property(lambda self: True))
    assert player.stop("battle")["stop_mode"] == "battle"
    assert player.status()["stop_note"] == "已预约本场结算后停止"
    tools = mcp.Tools(player)
    assert "已取消" in asyncio.run(tools.stop_run({"mode": "cancel"}, 1))
    assert player.status()["stop_mode"] is None
    assert "已预约本面首领结算后停止" in asyncio.run(tools.stop_run({"mode": "plane"}, 1))
    assert "已请求停止" in asyncio.run(tools.stop_run({}, 1))
    assert player.status()["stopping"] and player.status()["stop_mode"] is None
    assert "没有改" in asyncio.run(tools.stop_run({"mode": "battle"}, 1))


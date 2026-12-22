"""暂停和继续(设计文档 7.1、8.2):任何一次键鼠操作之前都能停住,继续后从原处接着做;外部 agent 收到暂停说明。"""

import asyncio
import json
import threading
import time
from contextlib import suppress

import pytest
from PIL import Image

from cwagent.brain.screen_agent import ACT_TOOL, Action
from cwagent.capture import Frame
from cwagent.device import UserInterrupt, ViewChanged
from cwagent.llm import LLMStopped, Message
from cwagent.llm.external import BRIDGE, EXTERNAL, ExternalBridge
from cwagent.orchestrator.loop import HELD_CHANGED, Runner, RunOptions, Trace
from cwagent.orchestrator.prepare import PrepareExecutor
from cwagent.orchestrator.screens import same_view
from cwagent.orchestrator.stop_plan import StopPlan
from cwagent.server import mcp
from cwagent.server.runs import PlayController
from cwagent.vision.ocr import TextBox
from tests.test_loop import FakeBrain, FakeOcr, Sim

ACT = {"analysis": "买核心", "actions": [{"type": "wait", "seconds": 1, "reason": "等"}]}


def _until(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, "没等到"
        time.sleep(0.01)


def _box(text, x=0.5, y=0.5):
    return TextBox(text, x, y, 0.05, 0.02, 0.9)


# ---------------------------------------------------------------- 停止计划


def test_plan_holds_until_resume_or_stop():
    plan = StopPlan()
    assert not plan.paused and plan.held_s == 0
    for release in (plan.resume, plan.set):
        plan.pause()
        t = threading.Thread(target=plan.hold)
        t.start()
        _until(lambda: plan.held)
        time.sleep(0.05)
        release()
        t.join(2)
        assert not t.is_alive() and not plan.paused and not plan.held
    assert plan.held_s >= 0.05       # 停了两次各 0.05 秒,留出 Windows 时钟的误差
    with pytest.raises(ValueError):
        plan.pause()                 # 已经在停止了


def test_same_view_notices_numbers_and_new_texts():
    page = [_box(t) for t in ("备战阶段", "金币 36", "5/6", "流萤", "忘归人", "知更鸟", "星期日", "云璃", "花火", "刷新")]
    assert same_view(page, list(page))
    assert not same_view(page, [_box("金币 38") if b.text == "金币 36" else b for b in page])
    assert not same_view(page, page + [_box("选择一个增益"), _box("确认")])


# ---------------------------------------------------------------- 主循环


class PausingSim(Sim):
    """和 WindowsDevice 一样每次输入前先调 hold;到第 at 次输入时点暂停,停住后执行 meddle(有人动游戏),再继续。"""

    def __init__(self, *args, at, meddle=None):
        super().__init__(*args)
        self.hold = None
        self.at, self.meddle, self.plan, self.inputs = at, meddle, StopPlan(), 0

    def _do(self, action):
        self.inputs += 1
        if self.inputs == self.at:
            self.plan.pause()

            def person():
                _until(lambda: self.plan.held)
                if self.meddle:
                    self.state = self.meddle
                time.sleep(0.05)      # Windows 的时钟约 15.6 毫秒才跳一次,停得太短量出来是 0
                self.plan.resume()
            threading.Thread(target=person).start()
        if self.hold is not None:
            self.hold()
        super()._do(action)


PAGES = {"event": [("神秘商人", 0.5, 0.2), ("选项甲", 0.5, 0.4), ("选项乙", 0.5, 0.6)],
         "other": [("银河商店", 0.5, 0.2), ("选项丙", 0.5, 0.4), ("选项丁", 0.5, 0.6)]}


def _runner(tmp_path, sim, plans):
    brain = FakeBrain(plans)
    return Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda _: None, settle=False), brain


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    import cwagent.orchestrator.loop as loop

    monkeypatch.setattr(loop, "ACTION_GAP", 0)


def _clicks():
    return [Action(type="click", x=0.5, y=0.4), Action(type="click", x=0.5, y=0.6)]


@pytest.mark.parametrize("at", [1, 2])
def test_pause_in_the_middle_of_the_actions_goes_on_from_there(tmp_path, at):
    sim = PausingSim(PAGES, "event", lambda *_: None, at=at)
    r, _ = _runner(tmp_path, sim, {"other": [_clicks()]})
    assert r.run(RunOptions(max_steps=1, stop=sim.plan)) == "max_steps"
    assert [a for a in sim.actions if a[0] == "click"] == [("click", 0.5, 0.4), ("click", 0.5, 0.6)]
    step = json.loads((tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert step["timing"]["paused"] > 0 and "paused" not in step["timing"].get("phases", {})


def test_actions_are_dropped_when_someone_touched_the_game(tmp_path):
    sim = PausingSim(PAGES, "event", lambda *_: None, at=1, meddle="other")
    r, brain = _runner(tmp_path, sim, {"other": [_clicks(), [Action(type="pause", reason="够了")]]})
    assert r.run(RunOptions(max_steps=5, stop=sim.plan)) == "pause"
    assert sim.actions == []                                  # 停住的那一下和后面的都没点
    step = json.loads((tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert len(step["actions"]) == 1 and HELD_CHANGED in step["actions"][0]


@pytest.mark.parametrize("meddle", [None, "other"])
def test_pause_and_resume_while_the_model_is_thinking(tmp_path, meddle):
    """模型答完之前就继续了:这时没停住过,但有人动过游戏的话,照旧画面给的操作也不能做。"""
    sim = Sim(PAGES, "event", lambda *_: None)
    r, brain = _runner(tmp_path, sim, {"other": [_clicks()]})
    plan, decide = StopPlan(), brain.decide

    def thinking(*args, **kwargs):
        plan.pause()
        sim.state = meddle or sim.state
        plan.resume()
        return decide(*args, **kwargs)

    brain.decide = thinking
    r.run(RunOptions(max_steps=1, stop=plan))
    assert len(sim.actions) == (0 if meddle else 2)


def test_pause_between_steps_does_not_count_and_can_be_stopped(tmp_path):
    sim = Sim(PAGES, "event", lambda *_: None)
    r, brain = _runner(tmp_path, sim, {"other": [[Action(type="pause", reason="够了")]]})
    plan = StopPlan()
    plan.pause()
    done: list = []
    t = threading.Thread(target=lambda: done.append(r.run(RunOptions(max_steps=3, max_minutes=0.2 / 60, stop=plan))))
    t.start()
    _until(lambda: plan.held)
    time.sleep(0.4)
    assert brain.calls == []                                  # 暂停中不问模型
    plan.resume()
    t.join(5)
    assert done == ["pause"]                                  # 停了 0.4 秒,没算进 0.2 秒的时长上限

    plan = StopPlan()
    plan.pause()
    t = threading.Thread(target=lambda: done.append(r.run(RunOptions(max_steps=3, stop=plan))))
    t.start()
    _until(lambda: plan.held)
    plan.schedule("now")
    t.join(5)
    assert done[-1] == "stopped" and sim.actions == []


def test_view_change_is_not_swallowed_by_read_fallbacks():
    assert issubclass(ViewChanged, UserInterrupt)


def test_prepare_drops_the_rest_when_the_view_changed():
    class Dev:
        def grab(self):
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    done = []

    def raw(a, boxes):
        done.append(a.x)
        if len(done) == 2:
            raise ViewChanged(HELD_CHANGED)
        return "点击"

    ex = PrepareExecutor(Dev(), lambda image, region=None: [], raw=raw, sleep=lambda s: None)
    out = ex.run([Action(type="click", x=x, y=0.5) for x in (0.1, 0.2, 0.3)], [], None)
    assert done == [0.1, 0.2] and out.held and out.observe and HELD_CHANGED in out.results[-1]
    given = []
    ex.hold = lambda boxes: given.append(boxes) or (HELD_CHANGED if len(given) == 2 else None)
    done.clear()
    out = ex.run([Action(type="click", x=x, y=0.5) for x in (0.1, 0.2)], [], None)
    assert done == [0.1] and out.held and given == [[], None]   # 第一个操作前和模型决策时的画面比


# ---------------------------------------------------------------- 外部 agent


@pytest.fixture
def game(monkeypatch):
    """一局正在进行的外部 agent 对局:play() 在后台交出一个局面等回答。"""
    class Store:
        def load(self):
            from cwagent.config import AppConfig
            return AppConfig()

    class Runs:
        def list(self):
            return []

    player = PlayController(Store(), Runs(), device_factory=None)
    monkeypatch.setattr(PlayController, "running", property(lambda self: True))
    player._state.update(run_id="r1", profile=EXTERNAL)
    BRIDGE.begin(player._stop)
    player.replies = []

    def play(text="局面"):
        def ask():
            with suppress(LLMStopped):
                player.replies.append(BRIDGE.complete("s", [Message(role="user", content=text)], [ACT_TOOL]))

        t = threading.Thread(daemon=True, target=ask)
        t.start()
        _until(lambda: BRIDGE.status()["waiting"])
        return t

    player.play = play
    yield player
    player.stop()
    BRIDGE.end("stopped")


def _call(coro):
    """在后台跑一个 MCP 工具调用。"""
    out: list = []
    t = threading.Thread(daemon=True, target=lambda: out.append(asyncio.run(coro)))
    t.start()
    return t, out


def test_waiting_agent_hears_the_pause_and_the_resume(game):
    tools = mcp.Tools(game)
    t, out = _call(tools.wait({}, 1800))
    _until(lambda: BRIDGE.listening)
    game.pause()                                              # 网页上点暂停
    t.join(3)
    assert out[0].startswith("【对局已暂停】") and "再调用一次 wait" in out[0] and "continue_run" in out[0]
    assert asyncio.run(tools.hook({"event": "stop", "session": "s"}, 1)) == "{}"
    t, out = _call(tools.wait({}, 1800))                      # 挂着等继续
    _until(lambda: BRIDGE.listening)
    time.sleep(0.1)
    assert not out and game.status()["agent"]["listening"]
    game.resume()                                             # 网页上点继续
    game.play("新局面")
    t.join(3)
    assert out[0].startswith("【对局已继续】") and "新局面" in out[0] and "recheck" not in out[0]
    assert not BRIDGE.status()["listening"]
    assert "【对局已继续】" not in asyncio.run(tools.wait({}, 1))    # 只说一次


def test_act_is_refused_while_paused_and_the_turn_comes_back(game):
    tools = mcp.Tools(game)
    player = game.play()
    game.pause()
    text = asyncio.run(tools.act(dict(ACT), 1800))
    assert text.startswith("这次的操作没有执行。【对局已暂停】")
    _until(lambda: game._stop.held)
    out = asyncio.run(tools.continue_run({}, 5))              # agent 那边继续
    assert out.startswith("【对局已继续】") and "recheck" in out and "局面" in out and not game.status()["paused"]
    t, _ = _call(tools.act(dict(ACT), 0.2))
    player.join(3)
    t.join(3)
    assert game.replies[0].tool_calls[0].arguments == ACT


def test_agent_can_pause_and_short_waits_do_not_poll(game):
    tools = mcp.Tools(game)
    game.play()
    text = asyncio.run(tools.pause_run({}, 50))
    assert game.status()["paused"] and "不要反复调用 wait" in text
    assert asyncio.run(tools.wait({}, 0.2)).startswith("【对局仍在暂停】")
    assert json.loads(asyncio.run(tools.status({}, 1)))["paused"]
    assert asyncio.run(tools.pause_run({"run_id": "别的局"}, 1)).startswith("没有暂停")
    assert asyncio.run(tools.continue_run({"run_id": "别的局"}, 1)).startswith("没有继续")
    assert game.status()["paused"]
    game.resume()
    assert "没有在暂停" in asyncio.run(tools.continue_run({}, 1))


def test_old_wait_steps_aside_for_continue_run(game):
    """Claude Code 把挂着的 wait 转到后台,用户在对话里说继续时模型另调 continue_run:局面只交一次。"""
    tools = mcp.Tools(game)
    game.play()
    asyncio.run(tools.pause_run({}, 1800))
    t, old = _call(tools.wait({}, 1800))
    _until(lambda: BRIDGE.listening)
    new = asyncio.run(tools.continue_run({}, 5))
    t.join(3)
    assert "局面" in new and "这次 wait 不用处理" in old[0]


def test_pause_does_not_count_as_an_idle_agent():
    bridge = ExternalBridge(idle_seconds=0.3)
    plan = StopPlan()
    bridge.begin(plan)
    plan.pause()
    bridge.on_pause()
    out: list = []
    t = threading.Thread(target=lambda: out.append(
        bridge.complete("s", [Message(role="user", content="x")], [ACT_TOOL])))
    t.start()
    time.sleep(1.5)
    assert not out and not bridge.answer(ACT)
    plan.resume()
    bridge.on_resume()
    assert bridge.take(1) is not None and bridge.answer(ACT)
    t.join(3)
    assert out[0].tool_calls[0].arguments == ACT and out[0].latency_s < 0.5


def test_pause_api_needs_a_run(tmp_path):
    from fastapi.testclient import TestClient

    from cwagent.config import ConfigStore
    from cwagent.memory import MemoryStore
    from cwagent.server import create_app

    app = create_app(config_store=ConfigStore(tmp_path / "c.yaml"), knowledge_path=tmp_path / "none.sqlite",
                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "dist", runs_dir=tmp_path / "runs",
                     memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"), device_factory=None,
                     agents_file=tmp_path / "agents.json", prefs_file=tmp_path / "start_prefs.json")
    client = TestClient(app)
    assert client.post("/api/play/pause").status_code == 409
    assert client.post("/api/play/resume").status_code == 409
    assert client.get("/api/play").json()["paused"] is False


def test_overlay_shows_paused(tmp_path):
    from cwagent.overlay.state import build

    (tmp_path / "current.json").write_text(json.dumps({"phase": "act", "since": 1.0}), encoding="utf-8")
    view = build(tmp_path, {}, True, paused="已暂停")
    assert (view.status, view.tone, view.since) == ("已暂停", "pause", None)
    assert build(tmp_path, {}, True).tone == "busy"

from pathlib import Path

import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action, Decision
from cwagent.capture import Frame
from cwagent.orchestrator.loop import Runner, RunOptions, Trace
from cwagent.vision.board import SHOP_X
from cwagent.vision.ocr import TextBox


def test_settle_ignores_a_looping_local_glow_and_keeps_the_earlier_frame(tmp_path, monkeypatch):
    """乱流格一直在闪(位置每个节点随机):整屏平均差很小,不会让截图一直等(2026-11-17 实机两帧)。"""
    from cwagent.orchestrator import loop

    board = Path(__file__).parent / "fixtures" / "board"
    a, b = (Image.open(board / f"turbulence-{k}.jpg").convert("RGB") for k in "ab")
    assert loop.frame_diff(a, b) < loop.STABLE_DIFF

    class Frames:
        def __init__(self, images):
            self.images, self.count = iter(images), 0

        def grab(self):
            self.count += 1
            return Frame(image=next(self.images), timestamp=0.0)

    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    device = Frames([a, b])
    r = Runner(device, FakeBrain({}), Trace(tmp_path / "run"), ocr=object(), log=lambda _: None)
    assert r.settle().image is b and device.count == 2
    assert r._earlier(b) is a and r._earlier(a) is None

    # 整屏都在变(战斗、过场):最多比 STABLE_TRIES 次,用最后一帧,没有可核对的前一帧
    frames = [Image.new("RGB", (192, 108), "black" if i % 2 else "white") for i in range(loop.STABLE_TRIES + 1)]
    device = Frames(frames)
    r = Runner(device, FakeBrain({}), Trace(tmp_path / "run2"), ocr=object(), log=lambda _: None)
    assert r.settle().image is frames[-1] and device.count == loop.STABLE_TRIES + 1
    assert r._earlier(frames[-1]) is None


def test_settle_honors_stop_before_deciding(tmp_path):
    import threading

    from cwagent.device import UserInterrupt

    sim = Sim({"prepare": []}, "prepare", lambda *_: None)
    r = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=object(), log=lambda _: None)
    r._stop = threading.Event()
    r._stop.set()
    with pytest.raises(UserInterrupt, match="已停止"):
        r.settle()


class Sim:
    """假游戏:按状态返回截图(颜色编码状态),操作按规则切换状态;FakeOcr 按截图颜色返回这一状态的文字。"""

    def __init__(self, pages: dict[str, list], start: str, rules):
        self.pages, self.state, self.rules = pages, start, rules
        self.names = list(pages)
        self.actions: list[tuple] = []

    def grab(self):
        i = self.names.index(self.state)
        return Frame(image=Image.new("RGB", (192, 108), (i, i, i)), timestamp=0.0)

    def _do(self, action):
        self.actions.append(action)
        self.state = self.rules(self.state, action) or self.state

    def click(self, x, y, *, button="left"):
        self._do(("click", round(x, 3), round(y, 3)))

    def drag(self, x1, y1, x2, y2, *, duration=0.4, hold=0.0):
        self._do(("drag", round(x1, 3), round(y1, 3), round(x2, 3), round(y2, 3)))

    def key(self, key):
        self._do(("key", key))

    def scroll(self, x, y, notches):
        self._do(("scroll", notches))

    def move(self, x, y):
        pass


class FakeOcr:
    def __init__(self, sim: Sim):
        self.sim = sim

    def __call__(self, image, region=None):
        page = self.sim.pages[self.sim.names[image.convert("RGB").getpixel((0, 0))[0]]]
        return [TextBox(text=t, x=x, y=y, w=0.05, h=0.02, score=0.9) for t, x, y in page]


class FakeBrain:
    """按界面给出预设的操作,并像 ScreenAgent 一样维护回合状态。"""

    def __init__(self, plans: dict[str, list[list[Action]]]):
        self.plans = plans
        self.calls: list[tuple[str, str, int]] = []   # (界面, opening / observation, 回合 id)

    def opening(self, ep, boxes, *, ledger, hints="", names=None, nodes=None):
        self.calls.append((ep.screen, "opening", ep.id))
        self.ledger = ledger.render() if hasattr(ledger, "render") else ledger
        self.nodes = nodes
        return "open", []

    def observation(self, ep, results, boxes, *, screen, hints="", names=None):
        self.calls.append((screen, "observation", ep.id))
        self.results = results
        return "obs", []

    def decide(self, ep, text, recalled=None, on_delta=None, stop=None):
        ep.turns += 1
        ep.pending = ["call"]
        actions = self.plans[ep.screen].pop(0)
        ep.waiting = all(a.type == "wait" for a in actions)
        return Decision("想好了", actions, "主 C 走那刻夏" if ep.screen == "environment_choice" else None, [],
                        prompt=text, response=None, episode=ep.id, turn=ep.turns, role=ep.role)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    import cwagent.orchestrator.loop as loop

    monkeypatch.setattr(loop, "ACTION_GAP", 0)
    monkeypatch.setattr(loop.time, "sleep", lambda s: None)


def test_runner_reflexes_and_episode(tmp_path):
    pages = {
        "intro": [("本场对局首领", 0.3, 0.18), ("本局奇遇", 0.63, 0.58), ("菇菇兔", 0.65, 0.635), ("下一步", 0.73, 0.91)],
        "tap": [("点击空白处继续", 0.5, 0.89)],
        "env": [("投资环境", 0.5, 0.09), ("追击概念股", 0.77, 0.36), ("确认", 0.56, 0.91)],
        "end": [("对局评价", 0.5, 0.3), ("下一步", 0.5, 0.83)],
        "summary": [("对局胜利", 0.271, 0.184), ("羁绊信息", 0.544, 0.235), ("我的阵容", 0.428, 0.366), ("下一页", 0.5, 0.83)],
    }

    def rules(state, a):
        return {("intro", ("click", 0.73, 0.91)): "tap", ("tap", ("click", 0.5, 0.89)): "env",
                ("env", ("click", 0.56, 0.91)): "end", ("end", ("click", 0.5, 0.83)): "summary"}.get((state, a))

    sim = Sim(pages, "intro", rules)
    brain = FakeBrain({"environment_choice": [[Action(type="click_text", text="追击概念股"),
                                               Action(type="click_text", text="确认")]]})
    met = []
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), on_companion=lambda n, d: met.append((n, d)),
                    log=lambda m: None, settle=False)
    assert runner.run(RunOptions(max_steps=10)) == "settlement"
    assert met == [("菇菇兔", "")] and brain.calls == [("environment_choice", "opening", 1)]   # 开局界面只有名字
    # 「点击空白处继续」按提示文字本身的位置点(奇遇横幅的提示在 y≈0.655,固定点 0.62 点不到,2026-11-16 实机);
    # 这个用例里的提示在 0.89,所以点 0.89 而不是以前写死的 0.62
    assert sim.actions == [("click", 0.73, 0.91), ("click", 0.5, 0.89), ("click", 0.77, 0.36), ("click", 0.56, 0.91),
                           ("click", 0.5, 0.83)]                               # 整局结算页读完点一次「下一步」
    led = runner.ledger
    assert led.companion == "菇菇兔" and "本场对局首领" in led.intro
    assert led.direction == "主 C 走那刻夏"
    # 回合在结算界面结束,留一行记录;确认类按钮不进经历(2026-12-06 瘦身)
    assert led.history[-1] == "[开局 投资环境] 点击「追击概念股」"
    assert any(f.startswith("奇遇伙伴 菇菇兔") for f in led.facts)   # 开局信息记在整局已知事实里(设计文档 6.2)
    assert "菇菇兔" in brain.ledger                                    # 开场时模型看到了本局档案
    lines = (tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 5 and (tmp_path / "run" / "shots" / "0001.jpg").exists()
    import json
    cur = json.loads((tmp_path / "run" / "current.json").read_text(encoding="utf-8"))
    assert cur["notes"] == "主 C 走那刻夏" and cur["notes_step"] == 3          # 模型写的笔记和是第几步写的
    assert [(x["text"], x["state"]) for x in cur["decision"]["actions"]] == [
        ("点击「追击概念股」", "done"), ("点击「确认」", "done")]
    assert cur["phase"] == "rule" and cur["screen"] == "previous_run"          # 最后一步停在阵容总结页


def test_blank_and_popup_screens_skip_model(tmp_path):
    """过场画面直接等;模型操作后弹出的界面接着原来的回合(只交执行结果和新界面)。"""
    pages = {
        "loading": [("UID:103175008", 0.05, 0.97)],
        "strategy": [("请选择投资策略", 0.5, 0.1), ("团队力量•金", 0.5, 0.4), ("确认", 0.5, 0.9)],
        "popup": [("提示", 0.5, 0.3), ("确定选择这个投资策略吗", 0.5, 0.45), ("确定", 0.6, 0.6)],
        "result": [("挑战成功", 0.5, 0.2), ("获得金币总览", 0.5, 0.4), ("继续挑战", 0.8, 0.9)],
    }
    step = {"n": 0}

    def rules(state, a):
        return {("strategy", ("click", 0.5, 0.9)): "popup", ("popup", ("click", 0.6, 0.6)): "result"}.get((state, a))

    sim = Sim(pages, "loading", rules)
    real_grab = sim.grab

    def grab():
        step["n"] += 1
        if sim.state == "loading" and step["n"] > 1:
            sim.state = "strategy"
        return real_grab()

    sim.grab = grab
    brain = FakeBrain({"strategy_choice": [[Action(type="click_text", text="团队力量•金"),
                                            Action(type="click_text", text="确认")],
                                           [Action(type="click_text", text="确定")]]})
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    runner.run(RunOptions(max_steps=5))
    assert brain.calls == [("strategy_choice", "opening", 1), ("other", "observation", 1)]
    assert brain.results == ["点击「团队力量•金」", "点击「确认」"]
    assert sim.actions[-1] == ("click", 0.8, 0.9)                     # 结算界面:规则点「继续挑战」
    assert runner.episode is None
    assert runner.ledger.history[-1] == "[开局 投资策略] 点击「团队力量•金」"   # 确认类按钮不进经历(2026-12-06 瘦身)


def test_prepare_semantic_actions(tmp_path):
    shop = [("备战阶段", 0.12, 0.04), ("1-3", 0.12, 0.07), ("收起", 0.845, 0.909),
            ("银狼", 0.22, 0.28), ("3", 0.30, 0.28), ("黄泉", 0.36, 0.28), ("5", 0.44, 0.28)]
    pages = {
        "closed": [("备战阶段", 0.12, 0.04), ("1-3", 0.12, 0.07), ("商店", 0.845, 0.909)],
        "shop": shop,
        "bought": [b for b in shop if b[0] not in ("黄泉", "5")],
        "closed2": [("备战阶段", 0.12, 0.04), ("1-3", 0.12, 0.07), ("商店", 0.845, 0.909)],
        "battle": [("敌方行动中", 0.5, 0.1)],
    }

    def rules(state, a):
        if a == ("click", 0.845, 0.909) and state == "closed":
            return "shop"
        if a == ("click", SHOP_X[1], 0.15) and state == "shop":
            return "bought"
        if a == ("click", 0.845, 0.909) and state in ("shop", "bought"):    # 「收起」和「商店」在同一个位置
            return "closed2"
        if a == ("click", 0.946, 0.694) and state == "closed2":
            return "battle"
        return None

    sim = Sim(pages, "closed", rules)
    # 买、上场都核对通过,和 ready 一起发就接着出战,不再单独一轮(报告 P1-6,维护者 2026-11-19 同意)
    brain = FakeBrain({"prepare": [[Action(type="buy", slot=2), Action(type="move", zone="bench", index=1,
                                                                      to_zone="front", to_index=1),
                                    Action(type="ready")]]})
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    runner.macros = lambda *a: None     # 跳过收集节点、开晶矿
    runner.watch_battle = lambda n, record, sig: "battle"    # 模拟画面上的战斗不会结束
    runner.run(RunOptions(max_steps=4))
    assert brain.calls == [("prepare", "opening", 1)]
    kinds = [a[0] for a in sim.actions]
    assert kinds == ["click", "click", "click", "drag", "click"]      # 开商店、买、收起商店、拖上场、出战
    assert sim.actions[1] == ("click", SHOP_X[1], 0.15)
    assert runner.episode is None
    assert any(h.startswith("[1-3 备战]") and "操作:买商店第 2 格(黄泉);备战席1号 → 前台1号;出战" in h
               for h in runner.ledger.history)
    # 游戏内悬浮窗读的 current.json:这一轮的操作逐个做完,回执是程序的执行结果
    import json
    cur = json.loads((tmp_path / "run" / "current.json").read_text(encoding="utf-8"))
    acts = cur["decision"]["actions"]
    assert [x["state"] for x in acts] == ["done", "done", "done"]
    assert [x["text"] for x in acts] == ["买商店第 2 格", "备战席1号 → 前台1号", "出战"]
    assert acts[0]["receipt"] == "买商店第 2 格(黄泉)" and cur["decision"]["analysis"] == "想好了"


def test_ready_waits_when_the_batch_cannot_be_checked():
    """同一批里有点击这类程序核对不了的操作,或者有操作没成功,就先不出战,把局面交给模型。"""
    from cwagent.orchestrator.prepare import PrepareExecutor

    pages = {"prep": [("备战阶段", 0.12, 0.04), ("1-3", 0.12, 0.07), ("商店", 0.845, 0.909)]}
    sim = Sim(pages, "prep", lambda *_: None)
    ex = PrepareExecutor(sim, FakeOcr(sim), raw=lambda a, b: "点了", sleep=lambda s: None)
    boxes = FakeOcr(sim)(sim.grab().image)
    out = ex.run([Action(type="click_text", text="详情"), Action(type="ready")], boxes, [])
    assert not out.ready and out.observe and "核对不了" in out.results[-1]
    out = ex.run([Action(type="sell", zone="bench", index=3), Action(type="ready")], boxes, [])
    assert not out.ready and out.results[0].endswith("是空的") and "没成功" in out.results[-1]


def test_ready_transition_ignores_residual_prepare_screen(tmp_path, monkeypatch):
    pages = {
        "prepare": [("备战阶段", 0.24, 0.04), ("2-7", 0.24, 0.07),
                    ("商店", 0.845, 0.909), ("出战", 0.946, 0.694)],
        "battle": [("总伤害", 0.96, 0.09), ("2-7 0%", 0.38, 0.025)],
        "fade": [],
    }
    # 点出战后「备战阶段」先不见(出战过场),之后又读回残留的备战画面
    sim = Sim(pages, "prepare", lambda s, a: "fade" if a == ("click", 0.946, 0.694) else None)
    brain = FakeBrain({})
    ocr = FakeOcr(sim)
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=ocr, log=lambda _: None, settle=False)
    runner._node = "2-7"
    runner._finish_prepare({"step": 1}, [Action(type="ready")], ocr(sim.grab().image), set(), "prepare")
    assert sim.actions == [("click", 0.946, 0.694)] and runner._ready_at
    sim.state = "prepare"
    assert runner.step(2) == "prepare"
    assert sim.actions == [("click", 0.946, 0.694)] and not brain.calls
    monkeypatch.setattr(runner, "watch_battle", lambda *_: "battle")
    sim.state = "battle"
    assert runner.step(3) == "battle" and not runner._ready_at


def test_ready_facts_use_the_board_seen_right_before_ready(tmp_path):
    """本局经历里「出战时前台几人」按点出战前那一帧认的阵容写,不用回合开头的(2026-11-20:ready 和上场一起发时
    写成了「前台 0/4、场上 0 人」)。"""
    from cwagent.vision.board import Slot
    from cwagent.vision.hud import Hud

    pages = {"prepare": [("备战阶段", 0.24, 0.04), ("1-1", 0.24, 0.07), ("商店", 0.845, 0.909), ("出战", 0.946, 0.694)],
             "fade": []}
    sim = Sim(pages, "prepare", lambda s, a: "fade" if a == ("click", 0.946, 0.694) else None)
    ocr = FakeOcr(sim)
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=ocr, log=lambda _: None, settle=False)
    runner._node = "1-1"
    runner._last_hud = Hud(node="1-1", hp=80, gold=5, level=3, exp="0/4", deployed="3/3")
    runner._board = []                                   # 回合开头:场上没人
    seen = [Slot("front", 0, 0.41, 0.45, name="那刻夏", score=0.9, stars=1),
            Slot("back", 0, 0.35, 0.64, name="符玄", score=0.9, stars=1),
            Slot("back", 1, 0.41, 0.64, name="刻律德菈", score=0.9, stars=1)]
    runner.portraits = type("P", (), {"read": lambda self, image, **_: seen, "counts": {}})()
    runner._finish_prepare({"step": 1}, [Action(type="ready")], ocr(sim.grab().image), set(), "prepare")
    assert runner._ready_facts.startswith("出战时前台 1/4,场上 3 人")


def test_auto_shop_checks_current_frame_before_click(tmp_path, monkeypatch):
    pages = {
        "prepare": [("备战阶段", 0.24, 0.04), ("商店", 0.845, 0.909)],
        "battle": [("总伤害", 0.96, 0.09)],
    }
    sim = Sim(pages, "prepare", lambda *_: None)
    brain = FakeBrain({})
    ocr = FakeOcr(sim)
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=ocr, log=lambda _: None, settle=False)
    frame = sim.grab()
    sim.state = "battle"
    watched = []
    monkeypatch.setattr(runner, "watch_battle", lambda n, record, sig: watched.append(record) or "battle")
    assert runner.decide(1, frame, ocr(frame.image), "prepare", {"step": 1}, set()) == "battle"
    assert watched[0]["screen"] == "battle" and not sim.actions and not brain.calls


def test_shop_refused_during_intro_waits_instead_of_asking(tmp_path, monkeypatch):
    """开场动画期间点商店,游戏提示「该状态下不可使用」、商店不开:先等,不把没准备好的画面交给模型
    (2026-11-19 那局 1-4、1-9、2-6、2-7、3-2 的第一轮模型都只能 recheck)。等满 SHOP_WAITS 轮再交给模型。"""
    from cwagent.orchestrator import loop

    pages = {"prepare": [("备战阶段", 0.24, 0.04), ("1-4", 0.24, 0.07), ("该状态下不可使用", 0.5, 0.277),
                         ("商店", 0.845, 0.909), ("出战", 0.946, 0.694)]}
    sim = Sim(pages, "prepare", lambda *_: None)
    brain = FakeBrain({"prepare": [[Action(type="wait", seconds=1)]]})
    ocr = FakeOcr(sim)
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=ocr, log=lambda _: None, settle=False)
    runner._node = "1-4"
    monkeypatch.setattr(loop.time, "sleep", lambda s: None)
    runner.prepare.sleep = lambda s: None
    monkeypatch.setattr(runner, "macros", lambda *a: None)
    frame = sim.grab()
    for i in range(loop.SHOP_WAITS):
        record = {"step": i}
        assert runner.decide(i, frame, ocr(frame.image), "prepare", record, set()) == "prepare"
        assert record["actions"][0].startswith("开场动画还没放完") and not brain.calls
    runner.decide(9, frame, ocr(frame.image), "prepare", {"step": 9}, set())
    assert brain.calls and brain.calls[0][:2] == ("prepare", "opening")


def test_action_requires_fields():
    import pytest
    from pydantic import ValidationError

    from cwagent.brain.screen_agent import Action, action_text

    with pytest.raises(ValidationError):
        Action(type="click", y=0.5)
    with pytest.raises(ValidationError):
        Action(type="click_text")
    assert action_text(Action(type="scroll", notches=-6)).startswith("滚轮 -6")
    assert Action(type="wait").type == "wait"


def test_battle_screens_recognized():
    from cwagent.orchestrator.screens import classify
    from cwagent.vision.ocr import TextBox

    def boxes(*texts):
        return [TextBox(t, 0.5, 0.1 * i, 0.1, 0.03, 0.9) for i, t in enumerate(texts)]

    assert classify(boxes("1-6 0%", "29551")) == "battle"
    assert classify(boxes("敌方行动中", "UID:1")) == "battle"
    assert classify(boxes("总伤害", "19066")) == "battle"
    assert classify(boxes("1-7", "0%", "55")) == "battle"
    assert classify(boxes("备战阶段", "1-7", "出战")) == "prepare"


def test_trace_accepts_numpy_numbers(tmp_path):
    import json

    import numpy as np

    t = Trace(tmp_path / "run")
    t.write({"x": np.float32(0.5), "n": np.int64(3)})
    t.close()
    assert json.loads((tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8")) == {"x": 0.5, "n": 3}


def test_tick_diff_signed():
    # device.windows 在非 Windows 上导入 ctypes.windll 会失败,只取纯函数测试
    src = (Path(__file__).resolve().parents[1] / "src/cwagent/device/windows.py").read_text(encoding="utf-8")
    start = src.index("def tick_diff")
    ns: dict = {}
    exec(src[start:src.index("\n\n\n", start)], ns)
    tick_diff = ns["tick_diff"]
    assert tick_diff(1000, 1016) == -16                 # 系统记录的输入略早于 agent 记录的时间:不算有人操作
    assert tick_diff(5000, 1000) == 4000
    assert tick_diff(10, 0xFFFFFFF0) == 26               # 回绕


def test_user_interrupt_stops_run(tmp_path):
    from cwagent.device import UserInterrupt

    sim = Sim({"tap": [("点击空白处继续", 0.5, 0.89)]}, "tap", lambda s, a: None)

    def boom(x, y, *, button="left"):
        raise UserInterrupt("检测到有人在动鼠标")

    sim.click = boom
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    assert runner.run(RunOptions(max_steps=5)) == "interrupted"


def test_stuck_node_warns_then_pauses(tmp_path):
    """同一节点反复开备战回合(例如每次都被别的界面打断):第 3 次提醒,第 5 次暂停。"""
    pages = {"prep": [("备战阶段", 0.12, 0.04), ("1-8", 0.12, 0.07), ("收起", 0.845, 0.909)],
             "tea": [("幕后茶歇", 0.5, 0.15), ("享用茶歇", 0.8, 0.6), ("返回备战界面", 0.9, 0.06)]}

    def rules(state, a):
        if a == ("click", 0.946, 0.694):
            return "tea"
        if a == ("click", 0.9, 0.06):
            return "prep"
        return None

    sim = Sim(pages, "prep", rules)

    class Brain(FakeBrain):
        def opening(self, ep, boxes, *, ledger, hints="", names=None, nodes=None):
            self.hints = getattr(self, "hints_all", []) + [hints]
            self.hints_all = self.hints
            return super().opening(ep, boxes, ledger=ledger, hints=hints, names=names, nodes=nodes)

    brain = Brain({"prepare": [[Action(type="ready")]] * 10,
                   "tea_break": [[Action(type="click_text", text="返回备战界面")]] * 10})
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    runner.macros = lambda *a: None
    assert runner.run(RunOptions(max_steps=30)) == "pause"
    assert [c for c in brain.calls if c[0] == "prepare"] == [("prepare", "opening", i) for i in (1, 3, 5, 7)]
    assert "第 3 次进入备战回合" in brain.hints_all[4] and "第 3 次" not in brain.hints_all[2]
    assert sum(h.startswith("[1-8 备战]") for h in runner.ledger.history) == 4


@pytest.mark.parametrize("closable", [True, False])
def test_item_panel_left_open_at_the_turn_limit_goes_back_to_the_model(tmp_path, closable):
    """决策次数用完时道具选择面板还开着,「出战」被挡住:重新开回合让模型处理面板,不去点出战;
    面板一直关不掉就按同一节点第 5 次开回合暂停。原来会一直点被挡住的「出战」。"""
    prep = [("备战阶段", 0.12, 0.04), ("1-8", 0.12, 0.07), ("收起", 0.845, 0.909)]
    panel = prep + [("简易武装箱", 0.535, 0.056), ("请选择1个", 0.535, 0.091), ("以太钻头", 0.308, 0.309),
                    ("折叠小刀", 0.460, 0.310), ("量产型装甲", 0.611, 0.310), ("幸运星", 0.762, 0.310)]
    pages = {"prep": prep, "panel": panel, "battle": [("敌方行动中", 0.5, 0.1)]}
    ready, item, option = ("click", 0.946, 0.694), ("click", 0.3, 0.8), ("click", 0.308, 0.309)

    def rules(state, a):
        if closable and (state, a) == ("panel", option):
            return "prep"
        return {("prep", item): "panel", ("prep", ready): "battle"}.get((state, a))

    sim = Sim(pages, "prep", rules)
    pick = [Action(type="click", x=0.308, y=0.309)]
    plans = [[Action(type="wait", seconds=1)], [Action(type="click", x=0.3, y=0.8)]]    # 最后一次决策点开了道具
    plans += [pick, [Action(type="ready")]] if closable else [pick] * 10
    brain = FakeBrain({"prepare": plans})
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False,
                    prepare_turns=1)
    runner.macros = lambda *a: None
    runner.watch_battle = lambda n, record, sig: "battle"
    result = runner.run(RunOptions(max_steps=20))
    if closable:
        assert sim.state == "battle" and sim.actions.count(ready) == 1
        assert [c[2] for c in brain.calls] == [1, 1, 2, 2]
    else:
        assert result == "pause" and ready not in sim.actions
        assert [c[2] for c in brain.calls] == [1, 1, 2, 2, 3, 3, 4, 4]


def test_ready_prepare_waits_for_popup(tmp_path):
    """关键操作前等奇遇伙伴的弹窗动画过去、画面静止,商店开着就先收起。"""
    from cwagent.orchestrator.loop import overlay_texts

    base = [("备战阶段", 0.12, 0.04), ("1-1", 0.12, 0.07), ("前台区域", 0.5, 0.29), ("3/3", 0.5, 0.24),
            ("商店", 0.845, 0.909), ("出战", 0.94, 0.69)]
    pages = {"popup": base + [("团队规模提升", 0.5, 0.18), ("杨叔", 0.5, 0.55)], "clean": base}
    sim = Sim(pages, "popup", lambda s, a: None)
    grabs = {"n": 0}
    real = sim.grab

    def grab():
        grabs["n"] += 1
        if grabs["n"] > 2:
            sim.state = "clean"
        return real()

    sim.grab = grab
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    frame, boxes = runner.ready_prepare()
    assert sim.state == "clean" and not overlay_texts(boxes) and grabs["n"] >= 3   # 弹窗在时一直等
    assert overlay_texts(FakeOcr(sim)(sim.grab().image)) == []
    from cwagent.vision.ocr import TextBox as TB
    assert overlay_texts([TB("团队规模提升", 0.5, 0.18, 0.1, 0.03, 0.9), TB("后台区域", 0.5, 0.57, 0.1, 0.03, 0.9)]) == ["团队规模提升"]


def test_ready_prepare_waits_for_auto_shop_after_banner(tmp_path, monkeypatch):
    """回合开头棋盘中间先播「备战阶段」横幅,播完商店才自动展开(2026-12-21 录像):横幅在时画面再静也不算就绪,
    横幅消失后等商店弹出来、收起后才返回。原来横幅期间就判定就绪,收集节点的点击正好落在刚弹出的商店第 1 格上。"""
    import cwagent.orchestrator.loop as loop
    from cwagent.orchestrator.loop import prep_banner
    from cwagent.vision.ocr import TextBox as TB

    monkeypatch.setattr(loop, "SHOP_AFTER_BANNER", 0.8)
    base = [("备战阶段", 0.245, 0.042), ("2-1", 0.245, 0.07), ("出战", 0.947, 0.694)]
    pages = {"banner": base + [("商店", 0.845, 0.909), ("备战阶段", 0.5, 0.469)],
             "closed": base + [("商店", 0.845, 0.909)],
             "shop": base + [("收起", 0.845, 0.909), ("免费刷新", 0.842, 0.451)]}
    sim = Sim(pages, "banner", lambda s, a: "closed" if a == ("click", 0.845, 0.909) else None)
    grabs = {"n": 0}
    real = sim.grab

    def grab():
        grabs["n"] += 1
        if grabs["n"] == 4:
            sim.state = "closed"         # 横幅播完
        elif grabs["n"] == 6:
            sim.state = "shop"           # 过一会儿商店自己展开
        return real()

    sim.grab = grab
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    runner._node = "2-1"
    frame, boxes = runner.ready_prepare()
    assert ("click", 0.845, 0.909) in sim.actions                # 等到了自动展开,并且收起了
    assert sim.state == "closed" and runner._prep_settled == "2-1"
    n = grabs["n"]
    runner.ready_prepare()
    assert grabs["n"] - n == 2                                   # 这个节点等过了:再调用只看两眼确认静止

    assert prep_banner([TB("备战阶段", 0.5, 0.469, 0.1, 0.03, 0.9)])
    assert not prep_banner([TB("备战阶段", 0.245, 0.042, 0.1, 0.03, 0.9), TB("备战阶段", 0.149, 0.065, 0.1, 0.03, 0.9)])


def test_ready_prepare_waits_once_per_node_without_banner(tmp_path, monkeypatch):
    """没见过横幅也没见过商店展开的节点(1-1 开局就是这样)至少等 SHOP_AUTO_WAIT,之后同一节点不再等。"""
    import time

    import cwagent.orchestrator.loop as loop

    monkeypatch.setattr(loop, "SHOP_AUTO_WAIT", 1.0)
    sim = Sim({"closed": [("备战阶段", 0.245, 0.042), ("1-1", 0.245, 0.07), ("商店", 0.845, 0.909)]}, "closed",
              lambda s, a: None)
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    runner._node = "1-1"
    t0 = time.monotonic()
    assert runner.ready_prepare() is not None
    assert time.monotonic() - t0 >= 1.0
    t0 = time.monotonic()
    assert runner.ready_prepare() is not None
    assert time.monotonic() - t0 < 0.9


def test_crystal_timing(tmp_path, monkeypatch):
    """开晶矿的时机(参考 M7A):没开成只放过当前节点;备战席满了交给模型腾位置,出战前再开一次;出战前每个节点只拦一次。"""
    import cwagent.orchestrator.loop as loop
    from cwagent.orchestrator.macros import Crystals

    sim = Sim({"prep": [("备战阶段", 0.12, 0.04)]}, "prep", lambda s, a: None)
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    results = []
    monkeypatch.setattr(loop, "open_crystals", lambda *a, **k: results.pop(0))
    monkeypatch.setattr(runner, "ready_prepare", lambda **_: (sim.grab(), []))
    runner._surveyed = "1"
    runner._companion_done = True                                    # 奇遇伙伴只在第一位面收集完节点后读一次

    runner._node = "1-8"
    results[:] = [Crystals(1, 1, "手柄"), Crystals(1, 1, "鼠标")]
    assert runner.macros(None, [], "1-8") == "尝试划开晶矿(没变化)"
    assert runner.macros(None, [], "1-8") == "尝试划开晶矿(没变化)"
    assert runner.macros(None, [], "1-8") is None                  # 这个节点放过
    runner._node = "1-9"                                             # 下个节点照常再开(原来整局都不开了)
    results[:] = [Crystals(8, 0, "手柄")]
    assert runner.macros(None, [], "1-9") == "划开晶矿(8 个)"

    runner._node = "1-7"
    results[:] = [Crystals(3, 2, "手柄", full=True)]
    assert "备战席满了" in runner.macros(None, [], "1-7")
    assert runner.macros(None, [], "1-7") is None                  # 不在回合开头反复试,等模型腾位置
    hints, _ = runner._hints("prepare", sim.grab(), [], {"step": 1}, False)
    assert "晶矿还剩 2 个没开" in hints

    monkeypatch.setattr(loop, "find_orbs", lambda image: [(1400, 300, 28)] * 2)
    results[:] = [Crystals(2, 0, "手柄")]
    assert runner._crystals_before_ready().startswith("出战前划开晶矿(2 个)")
    assert runner._crystals_before_ready() is None                 # 同一节点只拦一次
    assert runner._crystal_full is None


def test_open_crystals_action_retries_after_automatic_limit(tmp_path, monkeypatch):
    from cwagent.brain.screen_agent import ACT_TOOL, ActInput
    from cwagent.orchestrator import loop
    from cwagent.orchestrator.macros import Crystals

    base = [("备战阶段", 0.12, 0.04), ("1-8", 0.12, 0.07)]
    pages = {"shop": base + [("收起", 0.845, 0.909)], "closed": base + [("商店", 0.845, 0.909)]}
    sim = Sim(pages, "shop", lambda _, a: "closed" if a == ("click", 0.845, 0.909) else None)
    ocr = FakeOcr(sim)
    runner = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=ocr, log=lambda _: None, settle=False)
    runner._node = "1-8"
    runner._crystal_fails["1-8"] = loop.CRYSTAL_TRIES
    runner._ready_checked = "1-8"

    def collect(device, image, *_args, **_kwargs):
        assert device is runner.device and sim.state == "closed"
        assert image.getpixel((0, 0))[0] == sim.names.index("closed")
        return Crystals(3, 0, "鼠标")

    monkeypatch.setattr(loop, "open_crystals", collect)
    assert runner._open_crystals(sim.grab().image) is None
    schema = ACT_TOOL.parameters["properties"]["actions"]["items"]["properties"]["type"]
    assert "open_crystals" in schema["enum"]
    act = ActInput.model_validate({"analysis": "还有晶矿", "actions": [{"type": "open_crystals"}, {"type": "ready"}]})
    result = runner.prepare.run(act.actions, ocr(sim.grab().image), None, final=True)
    assert result.results == ["划开晶矿(3 个)"]
    assert result.observe and not result.ready
    assert sim.actions == [("click", 0.845, 0.909)]
    assert "1-8" not in runner._crystal_fails


def test_environment_refresh_is_counted_by_card_names(tmp_path):
    """投资环境开局固定 1 次刷新,由程序记(维护者 2026-11-18):三张里至少两张换了名字才算刷新过,读错一张不算。"""
    sim = Sim({"prepare": []}, "prepare", lambda *_: None)
    r = Runner(sim, FakeBrain({}), Trace(tmp_path / "run"), ocr=object(), log=lambda _: None)

    def cards(*names):
        return [TextBox(n, x, 0.363, 0.1, 0.03, 0.9) for n, x in zip(names, (0.228, 0.5, 0.771))]

    r._track_env_refresh(cards("劳务派遣合同", "开拓银轨邀请", "人身意外险"), 1)
    assert r._env_left == 1
    r._track_env_refresh(cards("劳务派遣合同", "开拓银轨邀清", "人身意外险"), 2)   # OCR 读错一个字
    assert r._env_left == 1
    r._track_env_refresh(cards("刷刷刷", "召唤邀请", "人身意外险"), 3)
    assert r._env_left == 0


def test_every_step_records_its_timing(tmp_path):
    """每一步记下耗时(整步、模型、战斗、程序自己)、识别次数和每个操作的用时,报表按节点汇总程序耗时(2026-11-20)。"""
    import json

    from cwagent.replay import report

    pages = {"tap": [("点击空白处继续", 0.5, 0.89)], "env": [("投资环境", 0.5, 0.09), ("追击概念股", 0.77, 0.36),
                                                      ("确认", 0.56, 0.91)], "end": [("对局评价", 0.5, 0.3)]}

    def rules(state, a):
        return {("tap", ("click", 0.5, 0.89)): "env", ("env", ("click", 0.56, 0.91)): "end"}.get((state, a))

    sim = Sim(pages, "tap", rules)
    brain = FakeBrain({"environment_choice": [[Action(type="click_text", text="确认")]]})
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), log=lambda m: None, settle=False)
    runner.run(RunOptions(max_steps=5))
    steps = [json.loads(x) for x in (tmp_path / "run" / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
    timings = [s["timing"] for s in steps]
    assert all({"total", "model", "battle", "program", "ocr", "settle", "actions", "start"} <= set(t) for t in timings)
    # 分阶段计时:每步都有文字识别和存截图,执行点击类操作的那一步有 execute;净用时不超过整步
    assert all({"ocr", "shot"} <= set(t["phases"]) for t in timings)
    assert "execute" in timings[0]["phases"] and timings[0]["phases"]["ocr"]["count"] == timings[0]["ocr"][0]
    assert all(sum(p["self_s"] for p in t["phases"].values()) <= t["total"] + 0.01 for t in timings)
    assert timings[0]["ocr"][0] >= 1 and timings[0]["actions"][0][0] == "click"
    assert [a[0] for a in timings[1]["actions"]] == ["click_text"]
    # 和录像对齐用:开始时刻带日期、毫秒和时区;问模型、每个操作记距这一步开始的秒数(2026-11-24)
    from datetime import datetime
    assert datetime.fromisoformat(timings[0]["start"]).tzinfo is not None and "." in timings[0]["start"]
    assert "model_at" not in timings[0] and timings[1]["model_at"] >= 0
    assert all(len(a) == 3 and a[2] >= 0 for t in timings for a in t["actions"])
    text = report.render(tmp_path / "run")
    assert "程序秒" in text and "- 用时 " in text
    # 模型时间按这一轮全部请求算(查资料、重问的几次),不只是最后一次的 latency_s
    runner._begin_timing()
    record = {"step": 9, "decision": {"latency_s": 1.0, "model_s": 5.0}}
    runner._stamp_timing(record)
    assert record["timing"]["model"] == 5.0


def test_difficulty_is_unknown_when_the_run_did_not_start_from_the_difficulty_page(tmp_path):
    """接回存档或开始时已在对局里:没经过难度界面,难度记「未知」,不记设置的目标(issue #7)。"""
    import json
    import time

    pages = {"prepare": [("备战阶段", 0.24, 0.04), ("1-3", 0.24, 0.07), ("商店", 0.845, 0.909), ("出战", 0.946, 0.694)]}
    for chosen, expected in ((False, "未知"), (True, "A8-20")):
        sim = Sim(pages, "prepare", lambda *_: None)
        trace = Trace(tmp_path / f"run-{chosen}")
        trace.meta(difficulty="A8-20")
        runner = Runner(sim, FakeBrain({}), trace, ocr=FakeOcr(sim), log=lambda _: None, settle=False,
                        difficulty="A8-20")
        runner._difficulty_set = chosen
        runner._ready_at = time.monotonic()         # 出战过场:只等待,不问模型
        runner.step(1)
        assert runner.in_run
        assert json.loads((trace.root / "meta.json").read_text(encoding="utf-8"))["difficulty"] == expected
        assert runner.ledger.difficulty == expected

"""issue #5:用假游戏在同一步里换页,核对实际发出的键鼠操作。"""

import json

import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action
from cwagent.orchestrator import difficulty, loop, macros
from cwagent.orchestrator.loop import Runner, Trace
from tests.test_loop import FakeBrain, FakeOcr, Sim


PAYMENT = [("扫码支付", .5, .45)]
HOME = [("开始「货币战争」", .8, .9)]
SHOP = [("备战阶段", .12, .04), ("收起", .845, .909), ("刷新", .842, .451), ("开拓者1", .22, .28)]


@pytest.fixture
def trace(tmp_path, monkeypatch):
    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    trace = Trace(tmp_path / "run")
    yield trace
    trace.close()


@pytest.mark.parametrize("screen, page", [
    pytest.param("supply", [("补给阶段", .5, .1)], id="supply"),
    pytest.param("prepare", SHOP, id="prepare"),
])
def test_payment_between_model_actions_stops_the_batch(trace, screen, page):
    """通用执行和备战执行共用同一份操作列表。首击后已经出现支付框,不能再按键。"""
    sim = Sim({"start": page, "pay": PAYMENT}, "start", lambda *_: "pay")
    brain = FakeBrain({screen: [[Action(type="click", x=.4, y=.6), Action(type="key", key="escape")]]})
    runner = Runner(sim, brain, trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions == [("click", .4, .6)]
    record = json.loads((trace.root / "steps.jsonl").read_text(encoding="utf-8"))
    assert "扫码支付" in record["safety"] and "扫码支付" in record["texts"][0]
    assert json.loads((trace.root / "meta.json").read_text(encoding="utf-8"))["safety_stop"] == record["safety"]
    assert [op["state"] for op in trace.current.data["decision"]["actions"]] == ["done", "skipped"]
    with Image.open(trace.root / record["shot"]) as shot:
        assert shot.getpixel((0, 0))[0] == sim.names.index("pay")


def test_payment_while_waiting_for_model_stops_first_click(trace):
    """模型拿到的是补给页,答复到达时画面已经变了。期间没有暂停或继续。"""
    sim = Sim({"supply": [("补给阶段", .5, .1)], "pay": PAYMENT}, "supply", lambda *_: None)

    class Brain(FakeBrain):
        def decide(self, *args, **kwargs):
            sim.state = "pay"
            return super().decide(*args, **kwargs)

    brain = Brain({"supply": [[Action(type="click", x=.4, y=.6)]]})
    runner = Runner(sim, brain, trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions == []


def test_mode_selection_does_not_click_second_button_on_payment(trace):
    """开局规则一次返回「标准博弈」「进入标准博弈」两个点击。"""
    mode = [("标准博弈", .3, .4), ("进入标准博弈", .7, .8)]
    sim = Sim({"mode": mode, "pay": PAYMENT}, "mode", lambda *_: "pay")
    runner = Runner(sim, FakeBrain({}), trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions == [("click", .3, .4)]


def test_difficulty_stops_between_arrow_clicks(trace, monkeypatch):
    """从 A8-3 调到 A8-1,第一下就换了页。只模拟职级读数,列表点击走原逻辑。"""
    page = [("敌人难度", .4, .2), ("开始对局", .6, .9), ("A8", .09, .3)]
    sim = Sim({"difficulty": page, "pay": PAYMENT}, "difficulty", lambda *_: "pay")
    monkeypatch.setattr(difficulty, "read_layer", lambda *_: 3)
    runner = Runner(sim, FakeBrain({}), trace, difficulty="A8-1", ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions == [("click", *difficulty.DOWN_ARROW)]


@pytest.mark.parametrize("action, first", [
    pytest.param(Action(type="roll", stop_min_cost=5, max_refresh=2), ("click", .842, .451), id="roll"),
    pytest.param(Action(type="buy_exp", times=2), ("key", "f"), id="buy_exp"),
])
def test_single_prepare_action_stops_after_first_input_on_payment(trace, action, first):
    """一次操作也能触发多次输入。刷新或买经验后出现支付框,不能再按 D 或 F。"""
    sim = Sim({"shop": SHOP, "pay": PAYMENT}, "shop", lambda *_: "pay")
    brain = FakeBrain({"prepare": [[action]]})
    runner = Runner(sim, brain, trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions == [first]


def test_sell_does_not_accept_an_unrelated_confirmation(trace):
    """点「出售」后读到带「确认」的支付框。不能把它当作出售确认。"""
    pages = {"shop": SHOP, "detail": [("出售", .7, .6)], "pay": PAYMENT + [("确认", .55, .7)]}
    sim = Sim(pages, "shop", lambda page, _: "detail" if page == "shop" else "pay")
    brain = FakeBrain({"prepare": [[Action(type="sell", zone="bench", index=1, reason="腾位置")]]})
    runner = Runner(sim, brain, trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions[1:] == [("click", .7, .6)]


def test_plane_detail_does_not_retry_on_payment(trace, monkeypatch):
    """第一次没打开位面详情,重试前的整屏识别已读到支付框。"""
    board = [("备战阶段", .12, .04), ("商店", .845, .909), ("1-1", .12, .08)]
    sim = Sim({"board": board, "pay": PAYMENT}, "board", lambda *_: "pay")
    runner = Runner(sim, FakeBrain({}), trace, ocr=FakeOcr(sim), settle=False)
    monkeypatch.setattr(loop, "SHOP_AUTO_WAIT", 0)
    open_detail = macros.open_plane_detail
    monkeypatch.setattr(macros, "open_plane_detail", lambda *args: open_detail(*args, wait=0))
    assert runner.step(1) == "pause"
    assert sim.actions == [("click", *macros.TOP_FIRST_NODE)]


def test_node_result_stops_inside_hp_detail(trace):
    """读小队生命明细时换页,不能继续点空白、数据统计和旧页的「继续挑战」。"""
    result = [("挑战结束", .5, .21), ("小队生命值 12", .4, .46), ("继续挑战", .8, .9)]
    sim = Sim({"result": result, "pay": PAYMENT}, "result", lambda *_: "pay")
    runner = Runner(sim, FakeBrain({}), trace, ocr=FakeOcr(sim), settle=False)
    runner.in_run = True
    runner._battle_pending = ("1-2", "战斗结束", 14)
    assert runner.step(1) == "pause"
    assert len(sim.actions) == 1, sim.actions


def test_takeover_at_supply_then_home_is_leaving_the_run(trace):
    """从局内补给页接手,下一步回到首页时不应按开局流程重新进场。"""
    sim = Sim({"supply": [("补给阶段", .5, .1)], "home": HOME}, "supply", lambda *_: "home")
    brain = FakeBrain({"supply": [[Action(type="click", x=.4, y=.6)]]})
    runner = Runner(sim, brain, trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "supply"
    result = runner.step(2)
    assert sim.actions == [("click", .4, .6)]
    assert result == "pause"


def test_trailblazer_alias_does_not_hide_store_title(trace):
    """玩家名恰好与商城同名时,安全闸仍应看到左上角的原始标题。"""
    page = [("商城", .06, .05), ("点击空白处关闭", .5, .9)]
    sim = Sim({"store": page}, "store", lambda *_: None)
    runner = Runner(sim, FakeBrain({}), trace, ocr=FakeOcr(sim), settle=False, trailblazer="商城")
    result = runner.step(1)
    assert sim.actions == []
    assert result == "pause"


@pytest.mark.parametrize("screen, first, next_page", [
    pytest.param("environment_choice", [("投资环境", .5, .09), ("确认", .56, .91)], HOME, id="invest-to-home"),
    pytest.param("prepare", SHOP + [("后台区域", .505, .546)], PAYMENT, id="camera-to-payment"),
])
def test_new_frame_during_animation_is_checked_before_asking_model(trace, screen, first, next_page):
    """等待投资环境翻牌或备战镜头拉远时换页。截图和文字更新后不能沿用首帧的安全判断。"""
    class Transition(Sim):
        def grab(self):
            frame = super().grab()
            self.state = "next"
            return frame

    sim = Transition({"first": first, "next": next_page}, "first", lambda *_: None)
    brain = FakeBrain({screen: [[Action(type="click", x=.4, y=.6)]]})
    runner = Runner(sim, brain, trace, ocr=FakeOcr(sim), settle=False)
    assert runner.step(1) == "pause"
    assert sim.actions == []
    assert brain.calls == []

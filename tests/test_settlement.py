"""旧局评价、阵容总结和伤害统计的完整离开流程。"""

import json
from pathlib import Path
import re

from PIL import Image
import pytest

from cwagent.capture import Frame
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.orchestrator.screens import classify, companion_banner
from cwagent.vision.ocr import Ocr, TextBox

FIXTURES = Path(__file__).parent / "fixtures" / "settlement"


def pages():
    out = []
    for page in json.loads((FIXTURES / "startup-pages.json").read_text(encoding="utf-8")):
        boxes = []
        for line in page["texts"]:
            m = re.fullmatch(r"\(([\d.]+),([\d.]+)\) (.*)", line)
            boxes.append(TextBox(m[3], float(m[1]), float(m[2]), .08, .03, .9))
        out.append((page["expected_screen"], boxes))
    return out


def old_result():
    # 20261116-180853 的第 5～257 步:截图有下一步,OCR 只有以下四行。
    return [TextBox("挑战失败", .499, .218, .1, .03, .9),
            TextBox("小队生命值❤28", .5, .274, .1, .03, .9),
            TextBox("对局评价", .5, .347, .1, .03, .9),
            TextBox("UID:103175008", .051, .975, .1, .03, .9)]


def test_missing_next_button_uses_verified_position_and_stops_retrying(tmp_path):
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False)
    boxes = old_result()
    assert classify(boxes) == "settlement"
    record = {}
    for _ in range(4):
        actions = r.reflex("settlement", None, boxes, record, set())
        assert len(actions) == 1 and actions[0].type == "click"
        assert (actions[0].x, actions[0].y) == (.5, .832)
    assert record["note"] == "处理启动前的旧局结算"
    assert r.reflex("settlement", None, boxes, {}, set())[0].type == "pause"


def test_new_settlement_page_has_its_own_retry_budget(tmp_path):
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False)
    for _ in range(4):
        r.reflex("settlement", None, old_result(), {}, set())
    r.reflex("previous_run", Image.new("RGB", (192, 108)),
             [TextBox("返回货币战争", .8, .9, .1, .03, .9)], {}, set())
    next_page = [TextBox("对局总结", .5, .2, .1, .03, .9), TextBox("下一步", .5, .9, .1, .03, .9)]
    action = r.reflex("settlement", None, next_page, {}, set())[0]
    assert action.type == "click_text" and action.text == "下一步"


def test_old_result_pages_reach_home_without_a_model(tmp_path):
    observations = pages()

    class Game:
        current = 0

        def grab(self):
            return Frame(Image.new("RGB", (192, 108), (self.current, 0, 0)), timestamp=0)

        def click(self, x, y):
            # 三张结算页的推进按钮均在底部中间,点奇遇横幅位置不会推进。
            assert abs(x - .5) < .01 and abs(y - .832) < .01
            self.current += 1

    game = Game()
    runner = Runner(game, None, Trace(tmp_path / "run"), ocr=lambda im: observations[im.getpixel((0, 0))[0]][1],
                    settle=False, log=lambda _: None)
    for n, expected in enumerate(("settlement", "previous_run", "previous_run"), 1):
        assert runner.step(n) == expected
    assert game.current == 3
    assert classify(observations[game.current][1]) == "home"
    assert not runner.in_run
    runner.trace.close()


def test_real_summary_image_is_not_a_companion_banner():
    boxes = Ocr()(Image.open(FIXTURES / "summary-2-5.jpg"))
    assert companion_banner(boxes) is None
    assert classify(boxes) == "previous_run"


def test_result_columns_do_not_hide_a_reward_overlay():
    boxes = pages()[1][1]
    assert classify(boxes + [TextBox("点击空白处关闭", .5, .9, .1, .03, .9)]) == "tap_close"


@pytest.mark.parametrize("index,missing", [(1, {"对局未完成", "下一页"}), (2, {"返回货币战争"})])
def test_result_page_missing_button_uses_position_and_has_retry_limit(tmp_path, index, missing):
    boxes = [b for b in pages()[index][1] if b.text not in missing]
    assert classify(boxes) == "previous_run" and companion_banner(boxes) is None
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False)
    for _ in range(4):
        action = r.reflex("previous_run", None, boxes, {}, set())[0]
        assert action.type == "click" and (action.x, action.y) == (.5, .832)
    assert r.reflex("previous_run", None, boxes, {}, set())[0].type == "pause"


def test_summary_and_statistics_have_separate_retry_budgets(tmp_path):
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False)
    for _, boxes in pages()[1:3]:
        for _ in range(4):
            assert r.reflex("previous_run", None, boxes, {}, set())[0].type == "click_text"
    assert r.reflex("previous_run", None, boxes, {}, set())[0].type == "pause"


def _page(*texts):
    return [TextBox(t, .5, .1 + .05 * i, .08, .03, .9) for i, t in enumerate(texts)]


# 实机记录里的结算页(OCR 原文,坐标从略)
FINAL_WIN = _page("10", "挑战成功", "3-7", "首领", "火热连胜", "×15", "挑战进度", "100", "前往结算")   # 20261119-102131 第 238 步
FINAL_LOSS = _page("33", "挑战结束", "3-7", "首领", "挑战进度", "-24①", "前往结算")                 # 20261118-094054 第 192 步
HP_OUT = _page("12", "挑战结束", "2-1 战斗", "挑战进度", "-22①", "前往结算")                         # 20261114-092016 第 42 步
EVAL_WIN = _page("挑战成功", "小队生命值❤100", "对局评价", "SSS", "下一步")                           # 20261119-102131 第 240 步


def test_result_pages_follow_m7a():
    """M7A:带「继续挑战」或「前往结算」的是节点结算,程序点按钮;对局在带「对局评价」的整局结算页才结束。
    原来最终首领打赢的那页被认成 other 交给模型,打输的那页直接当成整局结束、没等到整局结算页。"""
    from cwagent.orchestrator.screens import match_outcome

    for boxes in (FINAL_WIN, FINAL_LOSS, HP_OUT):
        assert classify(boxes) == "node_result"
    assert classify(EVAL_WIN) == "settlement" and match_outcome(EVAL_WIN) == "通关"
    assert classify(old_result()) == "settlement" and match_outcome(old_result()) == "失败"


def test_final_result_page_leads_to_settlement_and_outcome(tmp_path):
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False)
    [action] = r.reflex("node_result", None, FINAL_WIN, {}, set())
    assert (action.type, action.text) == ("click_text", "前往结算")
    r.in_run = True
    record = {}
    [action] = r.reflex("settlement", None, EVAL_WIN, record, set())         # 读完结果再点一次「下一步」
    button = next(b for b in EVAL_WIN if b.text == "下一步")
    assert (action.type, action.x, action.y) == ("click", button.x, button.y)
    assert r.outcome == "通关" and not r.ended
    assert record["note"] == "对局结束:通关,剩余小队生命 100,对局评价 SSS"


# ---------------------------------------------------------------- 2026-12-07 那局的结尾(实机截图)

def _ocr(name):
    return Ocr()(Image.open(FIXTURES / name))


def test_faded_battle_end_hint_is_still_battle_end(tmp_path):
    """3-7 打完那一页「点击空白加速」半透明,OCR 读成「点寺空自加速」或干脆没读出,整页认成 other 交给了外部 agent,
    agent 15 分钟没回应,对局暂停在结算前。现在按标题加「挑战进度」认成战斗结算页,等按钮出来。"""
    from cwagent.orchestrator.screens import classify

    boxes = _ocr("battle-end-3-7-faded.jpg")
    assert classify(boxes) == "battle_end"
    misread = [TextBox("挑战成功", .499, .213, .1, .03, .9), TextBox("挑战进度", .5, .361, .1, .03, .9),
               TextBox("点寺空自加速", .5, .836, .1, .03, .9)]
    assert classify(misread) == "battle_end"
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False)
    assert [a.type for a in r.reflex("battle_end", None, misread, {}, set())] == ["click"]     # 认出提示就点
    for _ in range(3):
        assert [a.type for a in r.reflex("battle_end", None, boxes, {}, set())] == ["wait"]   # 没认出先等
    assert [(a.type, a.x, a.y) for a in r.reflex("battle_end", None, boxes, {}, set())] == [("click", .5, .83)]


def test_real_settlement_page_is_read_then_left(tmp_path):
    """开局后到了整局结算页:读胜负、剩余小队生命、对局评价,点「下一步」,在阵容总结页结束(维护者 2026-12-24)。"""
    from cwagent.orchestrator.screens import classify, settlement_info

    boxes = _ocr("result-3-7-win.jpg")
    assert classify(boxes) == "settlement"
    assert settlement_info(boxes) == {"outcome": "通关", "hp": 18, "rating": "B"}
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False, log=lambda _: None)
    r.in_run, r._node = True, "3-7"
    record = {}
    actions = r.reflex("settlement", None, boxes, record, set())
    while actions[0].type == "wait":
        actions = r.reflex("settlement", None, boxes, record, set())
    assert [(a.type, round(a.x, 2), round(a.y, 2)) for a in actions] == [("click", .5, .83)] and not r.ended
    assert r.final == {"node": "3-7", "outcome": "通关", "hp": 18, "rating": "B"}
    assert record["note"] == "对局结束:通关,打到 3-7,剩余小队生命 18,对局评价 B"
    assert r.reflex("previous_run", None, _ocr("summary-3-7-win.jpg"), {}, set()) == [] and r.ended
    assert r.final == {"node": "3-7", "outcome": "通关", "hp": 18, "rating": "B"}


def test_summary_page_in_run_also_ends_the_run(tmp_path):
    """结算页没认出、开局后直接看到阵容总结:对局也已结束,在这一页停下;原来会接着翻页回首页、再开一局。"""
    from cwagent.orchestrator.screens import classify, settlement_info

    boxes = _ocr("summary-3-7-win.jpg")
    assert classify(boxes) == "previous_run"
    assert settlement_info(boxes) == {"outcome": "通关", "hp": 18, "rating": "B"}
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False, log=lambda _: None)
    r.in_run = True
    assert r.reflex("previous_run", None, boxes, {}, set()) == [] and r.ended and r.outcome == "通关"
    r2 = Runner(None, None, Trace(tmp_path / "run2"), ocr=object(), settle=False)
    assert r2.reflex("previous_run", None, boxes, {}, set())[0].text == "下一页"            # 开局前的旧局照旧翻页


PREP_DONE = [("挑战成功", .5, .21), ("3-7首领", .45, .26), ("挑战进度", .5, .36), ("前往结算", .5, .83)]
END = [("挑战成功", .5, .217), ("小队生命值", .5, .275), ("对局评价", .5, .347), ("下一步", .5, .83)]
SUMMARY = [("对局胜利", .271, .184), ("小队生命值", .753, .184), ("18", .825, .184), ("本局奇遇", .428, .235),
           ("羁绊信息", .544, .235), ("我的阵容", .428, .366), ("下一页", .5, .83)]


def play_ending(tmp_path, monkeypatch, pages, rules):
    from tests.test_loop import FakeBrain, FakeOcr, Sim
    from cwagent.orchestrator import loop

    monkeypatch.setattr(loop.time, "sleep", lambda s: None)
    sim = Sim(pages, "prep_done", rules)
    brain = FakeBrain({})
    runner = Runner(sim, brain, Trace(tmp_path / "run"), ocr=FakeOcr(sim), settle=False, log=lambda _: None)
    runner.in_run, runner._node = True, "3-7"
    result = runner.run(loop.RunOptions(max_steps=30))
    runner.trace.close()
    assert result == "settlement" and runner.outcome == "通关" and not brain.calls      # 全程不问模型
    return sim, runner


def test_run_leaves_the_settlement_page_and_stops_on_the_summary(tmp_path, monkeypatch):
    pages = {"prep_done": PREP_DONE, "end": END, "summary": SUMMARY}
    click = ("click", .5, .83)
    sim, runner = play_ending(tmp_path, monkeypatch, pages,
                              lambda s, a: {("prep_done", click): "end", ("end", click): "summary"}.get((s, a)))
    assert sim.actions == [click, click] and sim.state == "summary"      # 阵容总结页上不再点「下一页」
    assert runner.final == {"node": "3-7", "outcome": "通关", "hp": 18}   # 结算页没读到的生命在总结页补上


def test_settlement_page_waits_for_its_button_and_gives_up_after_a_few_tries(tmp_path, monkeypatch):
    late = [t for t in END if t[0] != "下一步"]          # 刚出来时按钮还没显示(2026-12-06 实机)
    sim, _ = play_ending(tmp_path, monkeypatch, {"prep_done": PREP_DONE, "end": late},
                         lambda s, a: "end" if s == "prep_done" else None)
    clicks = [a for a in sim.actions if a[0] == "click"]
    assert clicks[1:] == [("click", .5, .832)] * 3 and sim.state == "end"      # 点不动就停在原页,结果照样记下


def test_unknown_page_after_leaving_settlement_ends_without_the_model(tmp_path, monkeypatch):
    click = ("click", .5, .83)
    sim, _ = play_ending(tmp_path, monkeypatch, {"prep_done": PREP_DONE, "end": END, "fade": [("确认", .5, .5)]},
                         lambda s, a: {("prep_done", click): "end", ("end", click): "fade"}.get((s, a)))
    assert sim.actions == [click, click]

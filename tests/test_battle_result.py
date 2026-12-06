"""战斗结果写回本局经历:结算页的胜负和小队生命(2026-11-21 deepseek 三局复盘,模型看不到输赢和血量变化)。"""

from cwagent.orchestrator.loop import Runner, Trace, battle_line
from cwagent.orchestrator.screens import node_outcome
from cwagent.vision.hud import Hud
from cwagent.vision.ocr import TextBox


def box(text, x, y):
    return TextBox(text, x, y, 0.05, 0.02, 0.9)


# 20261121-071907 那局的结算页文字(节选)
LOSS_END = [box("挑战结束", 0.499, 0.213), box("1-4战斗", 0.452, 0.264), box("挑战进度", 0.500, 0.371),
            box("小队生命值结算说明", 0.764, 0.480), box("未完成进度伤害", 0.693, 0.558), box("71", 0.499, 0.703),
            box("点击空白加速", 0.500, 0.832)]
LOSS_RESULT = [box("挑战结束", 0.499, 0.212), box("1-4战斗", 0.452, 0.264), box("小队生命值73", 0.384, 0.465),
               box("获得金币总览", 0.314, 0.525), box("继续挑战", 0.5, 0.83)]
WIN_RESULT = [box("挑战成功", 0.499, 0.213), box("2-1战斗", 0.452, 0.264), box("小队生命值3", 0.384, 0.465),
              box("继续挑战", 0.5, 0.83)]
LAST_LOSS = [box("挑战结束", 0.500, 0.213), box("2-5遭遇", 0.500, 0.264), box("挑战进度", 0.500, 0.358),
             box("-14①", 0.512, 0.682), box("前往结算", 0.500, 0.828)]


def test_node_outcome_reads_result_and_hp():
    assert node_outcome(LOSS_END) == ("负", None)           # battle_end 中间的大数字还在跳,不认
    assert node_outcome(LOSS_RESULT) == ("负", 73)
    assert node_outcome(WIN_RESULT) == ("胜", 3)
    assert node_outcome(LAST_LOSS) == ("负", None)
    # 「小队生命值」和数字分成两个框
    split = [box("挑战成功", 0.499, 0.213), box("小队生命值", 0.370, 0.465), box("82", 0.425, 0.466),
             box("3", 0.554, 0.574)]
    assert node_outcome(split) == ("胜", 82)
    # 整局结算的「挑战失败」在画面中间,不是节点结算的标题
    assert node_outcome([box("挑战失败", 0.499, 0.450), box("小队生命值", 0.486, 0.517), box("♥0", 0.533, 0.517)]) \
        == (None, None)


def test_battle_line_puts_result_and_hp_first():
    summary = "进度 0% → 最后读到 87%;行动值 125 → 最后读到 48;没认出阵亡横幅;用时 163 秒"
    assert battle_line("2-1", summary, "胜", 1, 3) == (
        "[2-1 战斗] 胜,小队生命 1 → 3(+2);进度 0% → 100%;行动值 125 → 最后读到 48;没认出阵亡横幅;用时 163 秒")
    lost = battle_line("1-6", "进度 0% → 最后读到 7%;用时 189 秒", "负", 60, 48)
    assert lost == "[1-6 战斗] 负,小队生命 60 → 48(-12);进度 0% → 最后读到 7%;用时 189 秒"
    assert battle_line("3-2", "进度 0% → 最后读到 0%", "负", None, None).startswith("[3-2 战斗] 负;")
    assert battle_line("1-1", "进度 0% → 最后读到 100%", None, 80, None).startswith("[1-1 战斗] 胜负没读到;")
    assert battle_line("2-5", "用时 9 秒", "负", None, 1) == "[2-5 战斗] 负,战后小队生命 1;用时 9 秒"


class Brain:
    def decide(self, *a, **k):
        raise AssertionError("不该问模型")


def runner(tmp_path):
    return Runner(object(), Brain(), Trace(tmp_path / "run"), ocr=object(), log=lambda _: None)


def test_battle_line_waits_for_the_node_result(tmp_path):
    r = runner(tmp_path)
    r._last_hud = Hud(node="1-4", hp=86, gold=25)
    r._battle_pending = ("1-4", "进度 0% → 最后读到 0%;用时 99 秒", 86)
    record = {"step": 40}
    r.reflex("battle_end", None, LOSS_END, record, set())
    assert r.ledger.history == []                            # 结算页还没出来,先不写
    record = {"step": 41}
    actions = r.reflex("node_result", None, LOSS_RESULT, record, set())
    assert actions[0].text == "继续挑战"
    assert r.ledger.history == ["[1-4 战斗] 负,小队生命 86 → 73(-13);进度 0% → 最后读到 0%;用时 99 秒"]
    assert record["outcome"] == {"result": "负", "hp": 73}
    # 之后的选择界面附「最近一次备战」时补上这场打完的血量
    assert r._after_text() == "之后打完 1-4:负,小队生命 73"


def test_pending_battle_is_written_before_the_next_battle(tmp_path):
    """结算页没认出来:下一场战斗开始前(或问模型前)照样写进经历,只是胜负没读到。"""
    r = runner(tmp_path)
    r._battle_pending = ("1-2", "进度 0% → 最后读到 100%", 82)
    r._flush_battle()
    assert r.ledger.history == ["[1-2 战斗] 胜负没读到;进度 0% → 最后读到 100%"]
    assert r._battle_pending is None
    r._flush_battle()
    assert len(r.ledger.history) == 1


# ---------------------------------------------------------------- 结算页「小队生命值结算说明」(2026-12-06 维护者要求)

from pathlib import Path   # noqa: E402

import pytest   # noqa: E402
from PIL import Image, ImageDraw   # noqa: E402

from cwagent.orchestrator import loop   # noqa: E402
from cwagent.orchestrator.macros import HpChange, hp_detail, hp_info_button   # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "settlement"


def test_hp_detail_reads_each_row_and_its_sign():
    """2026-12-06 实机 2-1 输了,点「i」后的弹窗。整屏识别把「-8」「+2」并成了「82」,逐行裁数字、看颜色才读得对;
    弹窗后面透出来的「数据统计」不算一行。"""
    from cwagent.vision.ocr import Ocr

    image = Image.open(FIXTURES / "hp-detail-2-1.jpg")
    ocr = Ocr()
    rows = hp_detail(image, ocr(image), ocr)
    assert [(r.name, r.delta) for r in rows] == [("基础伤害", -10), ("未完成进度伤害", -8), ("长线作战", 2)]


class LineOcr:
    """只认单行:按调用顺序返回给定的文字。"""

    def __init__(self, texts):
        self.texts = list(texts)

    def line(self, image, *, min_score=0.9):
        return self.texts.pop(0)


def test_hp_detail_takes_any_number_of_rows():
    """行数不固定(维护者):触发保险时多一行「保险机制 +N」。数字的正负看颜色,红扣绿加。"""
    image = Image.new("RGB", (1920, 1080), (20, 20, 30))
    draw = ImageDraw.Draw(image)
    title = box("小队生命值结算说明", 0.592, 0.329)
    names = ["基础伤害", "未完成进度伤害", "首领额外伤害", "长线作战", "保险机制"]
    colors = [(230, 60, 60)] * 3 + [(80, 220, 120)] * 2
    boxes = [title, box("数据统计", 0.609, 0.527), box("8", 0.554, 0.526)]
    for i, (name, color) in enumerate(zip(names, colors, strict=True)):
        y = 0.375 + i * 0.032
        boxes.append(TextBox(name, 0.481 + 0.012 * len(name), y, 0.024 * len(name), 0.026, 0.99))
        draw.rectangle((round(0.680 * 1920), round((y - 0.008) * 1080), round(0.700 * 1920), round((y + 0.008) * 1080)),
                       fill=color)
    rows = hp_detail(image, boxes, LineOcr(["-15", "9", "-3", "+2", "16"]))   # 有的负号、加号没读出来,按颜色补
    assert [r.text() for r in rows] == ["基础伤害 -15", "未完成进度伤害 -9", "首领额外伤害 -3", "长线作战 +2",
                                        "保险机制 +16"]


def test_hp_info_button_is_right_of_the_number():
    assert hp_info_button(LOSS_RESULT) == pytest.approx((0.384 + 0.025 + 0.015, 0.465))
    split = [box("小队生命值", 0.370, 0.465), box("82", 0.425, 0.466)]
    assert hp_info_button(split) == pytest.approx((0.425 + 0.025 + 0.015, 0.466))
    assert hp_detail(None, LOSS_RESULT, None) is None          # 没打开弹窗


INSURED = [box("挑战结束", 0.499, 0.212), box("3-2战斗", 0.452, 0.264), box("小队生命值1", 0.384, 0.465),
           box("获得金币总览", 0.314, 0.525), box("继续挑战", 0.5, 0.83)]


def test_loss_reads_hp_detail_and_notes_insurance(tmp_path, monkeypatch):
    rows = [HpChange("基础伤害", -15), HpChange("未完成进度伤害", -9), HpChange("长线作战", 2), HpChange("保险机制", 17)]
    seen = []
    monkeypatch.setattr(loop, "read_hp_detail", lambda device, ocr, log, boxes, debug=None: seen.append(boxes) or rows)
    r = runner(tmp_path)
    r._from_start = True
    assert r.insurance_text() == "保险机制还没触发"
    r._last_hud = Hud(node="3-2", hp=6, gold=43)
    r._battle_pending = ("3-2", "进度 0% → 最后读到 60%;用时 234 秒", 6)
    record = {"step": 152}
    actions = r.reflex("node_result", None, INSURED, record, set())
    assert seen == [INSURED] and actions[0].text == "继续挑战"
    detail = "基础伤害 -15、未完成进度伤害 -9、长线作战 +2、保险机制 +17"
    assert r.ledger.history == [f"[3-2 战斗] 负,小队生命 6 → 1(-5:{detail});进度 0% → 最后读到 60%;用时 234 秒"]
    assert record["hp_detail"][-1] == {"name": "保险机制", "delta": 17}
    assert r.insurance_text() == "保险机制已在 3-2 触发过"
    assert r._after_text() == f"之后打完 3-2:负,小队生命 1({detail})"
    # 同一个结算页再看到一次(继续挑战没点上)不再点开
    r.reflex("node_result", None, INSURED, {"step": 153}, set())
    assert len(seen) == 1


def test_win_skips_hp_detail(tmp_path, monkeypatch):
    """赢了明细只有「长线作战 +2」一行,不点开(维护者 2026-12-06)。"""
    monkeypatch.setattr(loop, "read_hp_detail", lambda *a, **k: pytest.fail("赢了不该点开明细"))
    r = runner(tmp_path)
    r._battle_pending = ("2-1", "进度 0% → 最后读到 87%", 1)
    r.reflex("node_result", None, WIN_RESULT, {"step": 1}, set())
    assert r.ledger.history == ["[2-1 战斗] 胜,小队生命 1 → 3(+2);进度 0% → 100%"]


def test_insurance_unknown_when_detail_missing_at_one_hp(tmp_path, monkeypatch):
    """输到 1 血、明细又没读出:说不准保险用掉没有,就不写;接着打的旧局(没从开局看起)也不写「还没触发」。"""
    monkeypatch.setattr(loop, "read_hp_detail", lambda *a, **k: None)
    r = runner(tmp_path)
    r._from_start = True
    r._battle_pending = ("3-2", "用时 9 秒", 6)
    r.reflex("node_result", None, INSURED, {"step": 1}, set())
    assert r.ledger.history == ["[3-2 战斗] 负,小队生命 6 → 1(-5);用时 9 秒"]
    assert r.insurance_text() == ""
    assert runner(tmp_path).insurance_text() == ""

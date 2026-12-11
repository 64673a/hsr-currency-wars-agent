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
from cwagent.orchestrator.macros import (   # noqa: E402
    Damage,
    HpChange,
    damage_stats,
    damage_text,
    damage_value,
    hp_detail,
    hp_info_button,
)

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


def test_win_skips_hp_detail_but_reads_damage(tmp_path, monkeypatch):
    """赢了明细只有「长线作战 +2」一行,不点开(维护者 2026-12-06);伤害输赢都读。赢了的那场最后读到的剩余行动值是余量。"""
    monkeypatch.setattr(loop, "read_hp_detail", lambda *a, **k: pytest.fail("赢了不该点开明细"))
    monkeypatch.setattr(loop, "read_damage", lambda *a, **k: [Damage("云璃", 9e7), Damage("藿藿", 0.0)])
    r = runner(tmp_path)
    r._battle_pending = ("2-1", "进度 0% → 最后读到 87%;剩余行动值 开打 125,最后读到 48;无阵亡", 1)
    record = {"step": 1}
    r.reflex("node_result", None, WIN_RESULT, record, set())
    assert r.ledger.history == ["[2-1 战斗] 胜,小队生命 1 → 3(+2);伤害占比 云璃 100%,其余 1 人不到 1%;"
                                "进度 0% → 100%;剩余行动值 开打 125,赢时约剩 48;无阵亡"]
    assert record["damage"] == [{"name": "云璃", "value": 9e7}, {"name": "藿藿", "value": 0.0}]
    assert record["damage_text"] == "云璃 100%,其余 1 人不到 1%"


def test_loss_keeps_the_last_action_value_reading():
    line = battle_line("2-2", "进度 0% → 最后读到 39%;剩余行动值 开打 125,最后读到 7;阵亡 2 次", "负", 75, 60,
                       "基础伤害 -10、未完成进度伤害 -7、长线作战 +2", "云璃 88%、砂金•戏浪 10%")
    assert line == ("[2-2 战斗] 负,小队生命 75 → 60(-15:基础伤害 -10、未完成进度伤害 -7、长线作战 +2);"
                    "伤害占比 云璃 88%、砂金•戏浪 10%;进度 0% → 最后读到 39%;剩余行动值 开打 125,最后读到 7;阵亡 2 次")


class OrderPortraits:
    """按调用顺序给名字,记下每次给的卡面大小。"""

    def __init__(self, names):
        self.names = {str(i): n for i, n in enumerate(names)}
        self.shapes = []

    def identify(self, card, only=None):
        self.shapes.append(card.shape[:2])
        return str(len(self.shapes) - 1), 0.8


def test_damage_panel_reads_every_column():
    """2026-12-06 实机 2-2 的「数据统计」面板:7 个人。面板外面模糊的背景也有彩色,不能当成头像卡。
    不带「万」的(「1」「0」)按 0 算;头像只给会点名的(占比到 1%)认。"""
    from cwagent.orchestrator.macros import DAMAGE_OCR
    from cwagent.vision.ocr import Ocr

    image = Image.open(FIXTURES / "damage-2-2.jpg")
    ocr = Ocr()
    portraits = OrderPortraits(["云璃", "砂金•戏浪", "万敌"])
    boxes = ocr(image, DAMAGE_OCR)
    rows = damage_stats(image, boxes, ocr, portraits)
    assert [r.name for r in rows] == ["云璃", "砂金•戏浪", "万敌", None, None, None, None]
    assert [r.value for r in rows] == pytest.approx([69106000, 7865000, 1070000, 207000, 0, 0, 0])
    assert len(portraits.shapes) == 3 and all(h == 95 and 78 <= w <= 86 for h, w in portraits.shapes)
    assert damage_text(rows) == "云璃 88%、砂金•戏浪 10%、万敌 1%,其余 4 人不到 1%"
    # 整屏漏了「107.0万」:那一列有柱子(约是最高那根的 1.5%),在列里补读回来;「20.7万」柱子只有 1 像素,漏了就按 0
    missed = [b for b in boxes if b.text not in ("107.0万", "20.7万")]
    rows = damage_stats(image, missed, ocr)
    assert [r.value for r in rows][2:4] == pytest.approx([1070000, 0])
    assert damage_stats(image, LOSS_RESULT, ocr) is None            # 面板没打开


def test_damage_panel_with_one_cost_cards():
    """1 费卡底部的色条是灰色的(2026-12-06 那局 1-1:忘归人、波提欧、试用 1 费),原来按饱和度找列一张都没找到。"""
    from cwagent.orchestrator.macros import DAMAGE_OCR
    from cwagent.vision.ocr import Ocr

    image = Image.open(FIXTURES / "damage-1-1-grey.jpg")
    ocr = Ocr()
    rows = damage_stats(image, ocr(image, DAMAGE_OCR), ocr, OrderPortraits(["忘归人", "波提欧"]))
    assert [(r.name, r.value) for r in rows] == [("忘归人", 47000), ("波提欧", 21000), (None, 0)]
    assert damage_text(rows) == "忘归人 69%、波提欧 31%,其余 1 人不到 1%"


def fixture_traits():
    """测试用的羁绊图标:只放会打伤害的那几个(DAMAGE_TRAITS,和对局里一样;data/ 不入库,单独放一份)。"""
    from cwagent.orchestrator.macros import DAMAGE_TRAITS, trait_mask

    icons = [(f.stem, trait_mask(Image.open(f))) for f in sorted((FIXTURES / "traits").glob("*.png"))]
    assert {n for n, _ in icons} == set(DAMAGE_TRAITS)
    return icons


def test_damage_panel_with_trait_columns():
    """羁绊也会打伤害(维护者 2026-12-06):仙舟舰队的星槎在面板里是一个羁绊格(深灰方块里的菱形图标,菱形按档位上色,
    1-6 古铜、1-7 银色),底下没有色条。原来整列漏掉:1-7 仙舟舰队 57% 是伤害第一,却写成「云璃 79%」。"""
    from cwagent.orchestrator.macros import DAMAGE_OCR
    from cwagent.vision.ocr import Ocr

    ocr = Ocr()
    image = Image.open(FIXTURES / "damage-trait-bronze.jpg")
    rows = damage_stats(image, ocr(image, DAMAGE_OCR), ocr, OrderPortraits(["云璃", "桂乃芬"]), fixture_traits())
    assert [(r.name, r.trait) for r in rows[:3]] == [("云璃", False), ("仙舟舰队", True), ("桂乃芬", False)]
    assert damage_text(rows) == "云璃 79%、仙舟舰队(羁绊) 16%、桂乃芬 4%,其余 3 人不到 1%"
    image = Image.open(FIXTURES / "damage-trait-silver.jpg")
    rows = damage_stats(image, ocr(image, DAMAGE_OCR), ocr, OrderPortraits(["云璃", "飞霄", "桂乃芬"]), fixture_traits())
    assert rows[0].trait and rows[0].name == "仙舟舰队" and rows[0].value == pytest.approx(34692000)
    assert damage_text(rows) == "仙舟舰队(羁绊) 57%、云璃 34%、飞霄 5%、桂乃芬 4%,其余 3 人不到 1%"


def test_damage_values_and_text():
    assert damage_value("6910.6万") == pytest.approx(69106000) and damage_value("1.2亿") == pytest.approx(1.2e8)
    assert damage_value("0") == 0 and damage_value("9999") == 0 and damage_value("试用") is None   # 不到 1 万按 0
    rows = [Damage(None, 300.0), Damage("花火", 100.0), Damage("藿藿", None)]
    assert damage_text(rows) == "认不出的角色 75%、花火 25%(1 人的数字没读出,不算在内)"
    assert damage_text([Damage("藿藿", 0.0)]) == ""
    assert damage_text([Damage("云璃", 300.0), Damage(None, 100.0, trait=True)]) == "云璃 75%、认不出的羁绊 25%"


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


def test_choice_line_keeps_only_the_pick(tmp_path):
    """选择界面只记最后选了什么(2026-12-06 瘦身:3-2 投资策略那一行原来记了 15 次点击)。"""
    from cwagent.brain.screen_agent import Episode

    r = runner(tmp_path)
    r.episode = Episode(id=1, key=("strategy_choice", "3-2"), screen="strategy_choice", node="3-2", role="strategic",
                        max_turns=4)
    r.episode.done = ["点击「星间旅人星徽」"] * 3 + ["点击「刷新次数3」"] * 6 + ["点击「榜样的力量•彩」", "点击 (0.500,0.844)",
                                                                       "点击「确认」"]
    r.episode.chosen["augments"] = ("榜样的力量•彩", "战斗中,伤害统计排名第一的队员成为【榜样】……")
    r.episode.summary = "选彩位"
    r.close_episode()
    assert r.ledger.history == ["[3-2 投资策略] 选了「榜样的力量•彩」 | 小结:选彩位"]


def test_brief_ops_drops_program_details():
    from cwagent.orchestrator.loop import brief_ops

    done = ["放大区域 (0.25, 0.18, 0.5, 0.55)", "点击 (0.115,0.400)", "买商店第 1 格(希露瓦)",
            "把道具「冶金炉」拖到 (0.961,0.230);程序记的角色装备已全部清掉,以截图为准(结果看新截图)",
            "点击「刷新次数3」", "点击「遭遇其二」", "点击「遭遇其二」", "点击「选择」",
            "复查:已等动画放完,重新截图识别,结果见新的局面"]
    assert brief_ops(done) == "买商店第 1 格(希露瓦);把道具「冶金炉」拖到;点击「遭遇其二」×2"


def test_damage_panel_aoe_trait_and_trial_card():
    """2026-12-07 那局录像:群攻的【灵魂】转移的伤害单独成格(原来不在 DAMAGE_TRAITS 里,按角色认成了灵砂);
    试用的千冶•刃在全部角色里认是灵砂(0.77 对 0.75),按这场出战的人认才对。每场的伤害占比都写着两个「灵砂」。"""
    from cwagent.orchestrator.macros import DAMAGE_OCR
    from cwagent.vision.board import Portraits
    from cwagent.vision.ocr import Ocr

    ocr = Ocr()
    names = {"122202": "灵砂", "150702": "千冶•刃", "100402": "瓦尔特", "140402": "万敌"}
    portraits = Portraits(FIXTURES / "portraits", names)
    image = Image.open(FIXTURES / "damage-1-1-aoe-trial.jpg")
    boxes = ocr(image, DAMAGE_OCR)
    rows = damage_stats(image, boxes, ocr, portraits, fixture_traits(), lineup={"千冶•刃", "万敌", "瓦尔特"})
    assert [(r.name, r.trait) for r in rows] == [("瓦尔特", False), ("群攻", True), ("万敌", False), ("千冶•刃", False)]
    assert damage_text(rows) == "瓦尔特 79%、群攻(羁绊) 7%、万敌 7%、千冶•刃 6%"
    assert damage_stats(image, boxes, ocr, portraits, fixture_traits())[3].name == "灵砂"   # 不给出战阵容时认错

    # 2-7:相邻两列的「1572.2万」「860.1万」识别成了一个框,拆开后开拓银轨那一列才不漏
    image = Image.open(FIXTURES / "damage-2-7-aoe.jpg")
    rows = damage_stats(image, ocr(image, DAMAGE_OCR), ocr, None, fixture_traits())
    assert [(r.name, r.value) for r in rows if r.trait] == [("群攻", pytest.approx(183814000)),
                                                             ("开拓银轨", pytest.approx(8601000))]
    assert [r.value for r in rows][:7] == pytest.approx([2750625000, 682675000, 183814000, 84441000, 15722000,
                                                         8601000, 5290000])


def test_damage_trait_includes_beast_garden():
    """2026-12-11 那局奇兽花园奇美拉伤害每场都单独成格,原来不在 DAMAGE_TRAITS 里、按角色认成了长夜月。"""
    import numpy as np

    from cwagent.orchestrator.macros import DAMAGE_TRAITS, TRAIT_MIN, identify_trait, trait_mask

    assert "奇兽花园" in DAMAGE_TRAITS
    icons = fixture_traits()
    mask = trait_mask(Image.open(FIXTURES / "traits" / "奇兽花园.png").resize((42, 42)))
    card = np.full((95, 82, 3), (45, 42, 50), dtype=np.uint8)
    card[26:68, 20:62][mask > 0] = (240, 240, 240)
    name, score = identify_trait(card, icons)
    assert name == "奇兽花园" and score >= TRAIT_MIN

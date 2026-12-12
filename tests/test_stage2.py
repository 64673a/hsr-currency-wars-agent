"""阶段 2 验证:回合内不展开商店羁绊且观察轮不贴新条目、笔记不拉羁绊、选择界面按界面裁剪条目、标号滤乱码、开局界面只留首领。"""

from __future__ import annotations

from cwagent.brain.ledger import RunLedger
from cwagent.brain.screen_agent import Episode, ScreenAgent
from cwagent.config import ModelEndpoint
from cwagent.knowledge.index import Entity, NameIndex
from cwagent.orchestrator.screens import intro_bosses
from cwagent.vision.annotate import clickable
from cwagent.vision.ocr import TextBox


def _make_index(entities: list[Entity]) -> NameIndex:
    idx = NameIndex.__new__(NameIndex)
    idx.by_name = {}
    idx._by_key = {}
    idx._ignore = []
    for e in entities:
        idx.by_name.setdefault(e.name, []).append(e)
        idx._by_key.setdefault(e.name, []).append(e)
    idx._names = sorted(idx._by_key, key=len, reverse=True)
    return idx


def _boxes(*texts: str) -> list[TextBox]:
    return [TextBox(t, 0.5, 0.5, 0.1, 0.05, 0.95) for t in texts]


def test_2_1_observation_skips_shop_traits_and_look_only_rounds():
    idx = _make_index([
        Entity("roles", "花火", "4费 后台,定位 辅助,羁绊 连击。技能X", links=("连击",)),
        Entity("traits", "连击", "流派羁绊。长段羁绊说明", min_tier=2),
        Entity("roles", "千冶•刃", "4费 后台,定位 辅助,羁绊 追击。技能Y", links=("追击",)),
    ])
    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "")
    book = RunLedger()
    ep = Episode(id=1, key=("prepare", "1-5"), screen="prepare", node="1-5", role="tactical", max_turns=4)
    brain.opening(ep, _boxes(), ledger=book)

    # 回合内后续轮:商店出现花火和羁绊标签「连击」→ 只附花火,不展开羁绊全文
    text, _ = brain.observation(ep, ["刷新商店"], _boxes("花火", "连击"), screen="prepare")
    assert "花火" in text and "长段羁绊说明" not in text

    # 只做了 zoom/inspect/recheck 的轮次:完全不贴新条目
    ep.last_look_only = True
    text2, _ = brain.observation(ep, ["放大区域"], _boxes("千冶•刃"), screen="prepare")
    assert "## 新出现的条目" not in text2 and "技能Y" not in text2


def test_2_2_direction_mentions_skip_traits():
    idx = _make_index([
        Entity("roles", "花火", "4费 后台,定位 辅助,羁绊 能量。技能X", links=("能量",)),
        Entity("equipment", "永动机", "进阶装备。回能"),
        Entity("traits", "能量", "流派羁绊。长段能量说明", min_tier=2),
    ])
    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "")
    book = RunLedger()
    book.set_direction("不走能量,准备拿花火和永动机")
    ep = Episode(id=1, key=("prepare", "1-3"), screen="prepare", node="1-3", role="tactical", max_turns=4)
    text, _ = brain.opening(ep, _boxes(), ledger=book)
    assert "花火" in text and "永动机" in text
    assert "长段能量说明" not in text


def test_2_3_choice_screens_scope_entries():
    idx = _make_index([
        Entity("roles", "那刻夏", "1费 前台,定位 输出,羁绊 连击。很长的技能说明(攻略:终阵10篇)", links=("连击",)),
        Entity("traits", "连击", "流派羁绊。连击说明", min_tier=2),
        Entity("equipment", "反重力皮靴", "进阶装备。速度提高"),
        Entity("augments", "公司严选", "棱彩投资策略。开 4 费商店"),
        Entity("spotlights", "命定主角", "主角光环。羁绊提供 2 个计数"),
    ])
    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "")
    book = RunLedger()
    book.equip("那刻夏", "反重力皮靴")
    book.set_direction("留那刻夏和反重力皮靴")

    # 遭遇界面:不带全棋盘角色和装备全文
    ep_enc = Episode(id=1, key=("encounter_choice", 1), screen="encounter_choice", node="1-6", role="chooser", max_turns=4)
    t_enc, _ = brain.opening(ep_enc, _boxes("简单", "困难"), ledger=book)
    assert "## 条目说明" not in t_enc and "速度提高" not in t_enc and "很长的技能说明" not in t_enc

    # 投资策略界面:只带三张策略,不带全棋盘装备和笔记里的角色全文
    ep_str = Episode(id=2, key=("strategy_choice", 2), screen="strategy_choice", node="2-2", role="strategic", max_turns=4)
    t_str, _ = brain.opening(ep_str, _boxes("公司严选"), ledger=book)
    assert "开 4 费商店" in t_str
    entries_str = t_str.split("## 条目说明")[1].split("## 当前状态")[0]
    assert "反重力皮靴" not in entries_str and "很长的技能说明" not in entries_str

    # 光环界面:带候选光环、精简角色(无长技能)与相关羁绊,不带全棋盘装备全文
    ep_sp = Episode(id=3, key=("spotlight_choice", 3), screen="spotlight_choice", node="1-9", role="strategic", max_turns=4)
    t_sp, _ = brain.opening(ep_sp, _boxes("命定主角"), ledger=book, names=["那刻夏"])
    entries_sp = t_sp.split("## 条目说明")[1].split("## 当前状态")[0]
    assert "羁绊提供 2 个计数" in entries_sp
    assert "那刻夏:1费 前台,定位 输出,羁绊 连击" in entries_sp
    assert "很长的技能说明" not in entries_sp
    assert "连击说明" in entries_sp
    assert "反重力皮靴" not in entries_sp


def test_2_4_annotate_filters_garbage_ocr():
    for bad in ("è", "D", "à", "l", ".", "?", "éa", "  "):
        assert not clickable(bad), f"应过滤乱码: {bad!r}"
    for good in ("确认", "刷新", "下一步", "选择主角", "1", "∧", "∨", "×", "A8-20"):
        assert clickable(good), f"不应误滤: {good!r}"


def test_2_5_intro_bosses_strips_static_noise():
    boxes = [
        TextBox("本场对局首领", 0.5, 0.15, 0.1, 0.04, 0.99),
        TextBox("下次还填非常简单", 0.5, 0.19, 0.1, 0.04, 0.99),
        TextBox("本局奇遇", 0.2, 0.30, 0.1, 0.04, 0.99),
        TextBox("泡泡狼", 0.2, 0.34, 0.1, 0.04, 0.99),
        TextBox("阵营", 0.4, 0.28, 0.05, 0.04, 0.99),
        TextBox("史瓦罗", 0.4, 0.35, 0.08, 0.04, 0.99),
        TextBox("可可利亚", 0.6, 0.35, 0.08, 0.04, 0.99),
    ]
    assert intro_bosses(boxes) == "史瓦罗、可可利亚"

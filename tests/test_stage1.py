"""阶段 1 验证:光环羁绊修正、选择界面最新读数、非新鲜人口缓存不拦上场、奇遇变体、星徽撞名、残缺光环/仙舟清洗、view_delta 删除语义。"""

from __future__ import annotations

from types import SimpleNamespace

from PIL import Image

from cwagent.brain.ledger import RunLedger
from cwagent.brain.screen_agent import Action, Episode, ScreenAgent, view_delta
from cwagent.config import ModelEndpoint
from cwagent.knowledge.build import build
from cwagent.knowledge.clean import clean
from cwagent.knowledge.index import Entity, NameIndex, _describe
from cwagent.knowledge.sync import load_trait_notes
from cwagent.orchestrator import situation
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.orchestrator.prepare import PrepareExecutor
from cwagent.vision.hud import Hud
from cwagent.vision.ocr import TextBox


def _slot(zone: str, index: int, name: str, stars: int = 1):
    return SimpleNamespace(zone=zone, index=index, name=name, stars=stars, empty=False, x=0.5, y=0.5)


def test_1_1_spotlight_trait_modifier_counted_and_uncertain_guarded():
    facts = situation.RoleFacts(
        traits_of={"那刻夏": ["连击"], "星期日": ["连击"], "花火": ["连击"], "流萤": ["连击"]},
        costs={"那刻夏": {1}, "星期日": {3}, "花火": {4}, "流萤": {5}},
        display={"那刻夏": "那刻夏", "星期日": "星期日", "花火": "花火", "流萤": "流萤"},
        layers={"连击": [2, 4]},
    )
    board = [_slot("front", 0, "那刻夏"), _slot("front", 1, "花火"), _slot("back", 0, "流萤")]
    # 无光环时 3 人,差 1 人开 4 档
    plain = situation.traits(board, facts)
    assert any("连击 3 人" in x and "下一档差 1 人" in x for x in plain)
    # 命定主角 → 那刻夏 提供 2 个计数,算入后直接 4 人激活 4* 档!
    with_halo = situation.traits(
        board, facts,
        facts_lines=["已选主角光环 命定主角 → 那刻夏:该角色的所有羁绊提供 2 个计数"],
    )
    assert any("连击 4 人(含光环:那刻夏+1)(档位 2*,4*)" in x for x in with_halo)
    assert not any("下一档差 1 人" in x for x in with_halo)
    assert any("后台 1 号" in x for x in situation.tiles(
        board, facts, facts_lines=["已选主角光环 命定主角 → 那刻夏:该角色的所有羁绊提供 2 个计数"]))

    # 算不准的修正:不断言「下一档差 1 人」,注明未计入修正
    uncertain = situation.traits(
        board, facts,
        facts_lines=["已选投资策略 未知羁绊修正:随机使一个羁绊计数 +1"],
    )
    assert not any("下一档差 1 人" in x for x in uncertain)
    assert any("另有未计入的规则修正" in x for x in uncertain)


def test_1_2_choice_screen_uses_latest_vitals_with_source(tmp_path):
    r = Runner(None, SimpleNamespace(), Trace(tmp_path / "run"), ocr=object(), log=lambda _: None, settle=False)
    r._last_hud = Hud(node="1-8", hp=64, gold=30, level=5, exp="4/20", deployed="5/5")
    r._note_vitals(64, 30, "1-8 备战")
    # 茶歇/结算页回血到 84
    r._scan_screen_vitals([TextBox("小队生命值 84", 0.5, 0.5, 0.1, 0.05, 0.99)], "tea_break")
    text = r._choice_vitals_text([])
    assert "84" in text and "64" not in text and "茶歇" in text and "当前未读到" in text


def test_1_3_stale_deployed_cache_does_not_block_deploy():
    calls = []

    class DummyDev:
        def grab(self):
            return SimpleNamespace(image=Image.new("RGB", (100, 100), "black"))

        def click(self, x, y):
            calls.append(("click", x, y))

        def drag(self, x1, y1, x2, y2, **kw):
            calls.append(("drag", x1, y1, x2, y2))

    prep = PrepareExecutor(DummyDev(), ocr=lambda im: [], raw=lambda a, b: "", sleep=lambda s: None)
    prep.deployed = "4/4"
    prep.deployed_stale = True  # 没从本轮画面读到,只是旧缓存
    board = [
        _slot("front", 0, "A"), _slot("front", 1, "B"), _slot("front", 2, "C"), _slot("front", 3, "D"),
        SimpleNamespace(zone="back", index=0, name=None, stars=0, empty=True, x=0.4, y=0.6),
        _slot("bench", 0, "E"),
    ]
    # 桩掉 _drag_slot 直接返回成功(None)
    prep._drag_slot = lambda out, src, dst, boxes: (None, boxes)
    res = prep.run([Action(type="move", zone="bench", index=1, to_zone="back", to_index=1, reason="上场")], [], board)
    assert not any("上场已满" in r for r in res.results)

    # 新鲜读数 4/4 时仍正常拦下
    prep.deployed = "4/4"
    prep.deployed_stale = False
    res2 = prep.run([Action(type="move", zone="bench", index=1, to_zone="back", to_index=1, reason="上场")], [], board)
    assert any("上场已满(4/4)" in r for r in res2.results)


def test_1_4_companion_variants_hidden_after_detail_read():
    desc = _describe("companions", {"desc": "狂化变弱化", "flow_effects": ["改造投资策略"]})
    assert "本局具体效果以详情页读到的为准" in desc and "其他局可能出现的效果" in desc

    book = RunLedger()
    book.add_entry("泡泡狼", f"- [奇遇] 泡泡狼:{desc}")
    book.relevant = ["泡泡狼"]
    # 没读到详情前还能看到可能效果
    assert "泡泡狼" in book.render_entries()
    # 读到本局详情后,条目说明不再贴其他局变体
    book.add_fact("本局奇遇伙伴(详情页读到):泡泡狼:为你改造了本局的投资策略")
    assert "泡泡狼" not in book.render_entries()


def test_1_5_emblem_and_augment_same_name_isolated():
    idx = NameIndex.__new__(NameIndex)
    eq = Entity("equipment", "追击星徽", "星徽。装备者加入【追击】羁绊")
    aug = Entity("augments", "追击星徽", "金色投资策略。获得追击星徽和 1 个托帕")
    idx.by_name = {"追击星徽": [eq, aug]}
    idx._by_key = {"追击星徽": [eq, aug]}
    idx._names = ["追击星徽"]
    idx._ignore = []

    assert idx.get("追击星徽", kind="equipment") == [eq]
    assert idx.get("追击星徽", kind="augments") == [aug]

    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "")
    book = RunLedger()
    book.equip("花火", "追击星徽")
    ep = Episode(id=1, key=("prepare", "1-2"), screen="prepare", node="1-2", role="tactical", max_turns=4)
    text, _ = brain.opening(ep, [TextBox("追击星徽", 0.5, 0.5, 0.1, 0.05, 0.99)], ledger=book, names=["追击星徽"])
    assert "[装备] 追击星徽" in text
    assert "[投资策略] 追击星徽" not in text


def test_1_6_incomplete_spotlights_and_xianzhou_realtime_cleaned():
    cleaned = clean("小队累计穿戴0/12件。\n当前装备数： <variable type=x>0</variable>")
    assert "(局内实时值)" not in cleaned and "当前装备数" not in cleaned

    cfg = {
        "season_id": 2,
        "role_list": [],
        "trait_info_list": [
            {"trait_id": 400402, "trait_name": "救世主", "trait_type": 3},
            {"trait_id": 400102, "trait_name": "连携追击", "trait_type": 3},
        ],
        "equipment_list": [],
        "fight_augment_list": [],
        "portal_list": [],
        "spot_light_list": [
            {"id": 120902, "name": "救世主", "desc": "该角色失去所有羁绊，成为【救世主】："},
            {"id": 100800, "name": "连携追击", "desc": "获得羁绊【连携追击】。仅限【追击】角色生效："},
        ],
    }
    k = build(cfg, [], trait_notes=load_trait_notes())
    spots = {e.name: e.data["desc"] for e in k.entries["spotlights"]}
    assert "获得所有前台角色已激活的非独立羁绊效果" in spots["救世主"]
    assert "行动提前100%" in spots["连携追击"]


def test_1_7_view_delta_reports_removed_and_screen_or_marks_change_sends_full():
    prev = "## 局面要点\n- 经济:金币 20\n- 现在能合成:星航履\n- 地格:前台 1 号是【连击地格】\n## 截图标号\n1=出战"
    now = "## 局面要点\n- 经济:金币 18\n## 截图标号\n1=出战"
    delta = view_delta(prev, now)
    assert "经济:金币 18" in delta
    assert "相比上一轮已移除:现在能合成、地格" in delta
    assert "和上一轮相同,没再列出:截图标号" in delta

    # 标号变化或界面类型变化时发完整局面
    idx = SimpleNamespace(link=lambda texts, **kw: [], get=lambda name, **kw: [], mentions=lambda text: [])
    brain = ScreenAgent(ModelEndpoint(name="m", format="openai"), idx, [], "")
    ep = Episode(id=1, key=("prepare", "1-1"), screen="prepare", node="1-1", role="tactical", max_turns=4)
    ep.annotation = "## 截图标号\n1=出战"
    brain.opening(ep, [], ledger=RunLedger(), hints="## 局面\n- 前台:1号 银狼")
    ep.annotation = "## 截图标号\n1=确认\n2=取消"
    text, _ = brain.observation(ep, ["点击"], [], screen="prepare", hints="## 局面\n- 前台:1号 银狼")
    assert "1号 银狼" in text and "和上一轮相同" not in text

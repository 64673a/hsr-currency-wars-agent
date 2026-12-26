from cwagent.brain.ledger import MAX_LINE, RunLedger


def test_render_delta_sends_state_only_when_changed():
    book = RunLedger(difficulty="A8-1")
    book.guide = "攻略卡片" * 50
    first = book.render_delta()
    assert "攻略卡片" in first and "我的笔记" in first
    second = book.render_delta()
    assert "攻略卡片" not in second and "(和之前相同)" in second
    book.set_direction("主 C 景元")
    third = book.render_delta()
    assert "主 C 景元" in third and "攻略卡片" not in third


def test_entries_delta_sends_current_ones_not_received_yet():
    book = RunLedger()
    book.render_delta()
    book.add_entry("景元", "- [角色] 景元:……")
    book.relevant = ["景元"]
    assert "景元" in book.render_delta()
    assert "景元" not in book.render_delta()        # 收到过就不再发
    book.add_entry("白露", "- [角色] 白露:……")
    book.delivered_entries.add("白露")              # 回合中途已经随观察发过(episode.seen 和它是同一份)
    book.relevant = ["白露"]
    assert "白露" not in book.render_delta()


def test_mcp_role_upgrade_only_sends_new_text():
    book = RunLedger(relevant=["雪衣", "真珠"])
    book.set_entry("雪衣", "雪衣简述", level="brief")
    book.set_entry("真珠", "真珠前台", level="front")
    first = book.render_delta()
    assert "雪衣简述" in first and "真珠前台" in first
    book.set_entry("雪衣", "雪衣前台技能", level="front")
    assert "雪衣前台技能" in book.render_delta()
    book.set_entry("雪衣", "雪衣前台技能", level="full")
    book.set_entry("真珠", "真珠前台及后台技能", level="full")
    delta = book.render_delta()
    assert "雪衣" not in delta and "真珠前台及后台技能" in delta
    assert "雪衣前台技能" in book.render()
    assert "full" in book.delivered_levels["雪衣"]
    assert "## 新条目说明" not in book.render_delta()


def test_mcp_role_upgrade_checks_all_previously_sent_levels():
    book = RunLedger(relevant=["角色"])
    for level, body in [("front", "前台技能"), ("back", "后台技能")]:
        book.set_entry("角色", body, level=level)
        assert body in book.render_delta()
    book.set_entry("角色", "前台技能", level="full")
    assert "## 新条目说明" not in book.render_delta()


def test_equip_cap_and_unequip():
    book = RunLedger()
    for item in ("引擎", "手册", "引擎", "电锯"):
        book.equip("景元", item)
    assert book.equipped["景元"] == ["手册", "引擎", "电锯"]    # 一个角色最多 3 件,多出来说明前面的过期了
    book.equip("白露", "花")
    book.unequip("景元")
    assert list(book.equipped) == ["白露"]
    book.unequip()
    assert not book.equipped and "程序给角色穿上的装备" not in book.render_state()


def test_furnace_on_equipment_bar_keeps_role_gear():
    """冶金炉拖到装备栏里,角色的装备记录不变;拖到角色上,只清这个角色的;拖到别处才全清。"""
    from types import SimpleNamespace

    from cwagent.orchestrator.loop import Runner

    furnace = SimpleNamespace(id=350103, name="冶金炉")

    def drop(x2, y2, slot=None):
        book = RunLedger()
        book.equip("飞霄", "火力风暴潮")
        book.equip("三月七", "武器大师")
        me = SimpleNamespace(ledger=book, _slot_at=lambda x, y: slot, _privilege_role=None)
        text = Runner._used_item(me, SimpleNamespace(x2=x2, y2=y2), furnace)
        return book.equipped, text

    for x, y in ((0.961, 0.230), (0.961, 0.371), (0.836, 0.605)):   # 第 1、3 格,最后一列最后一格
        kept, text = drop(x, y)
        assert kept == {"飞霄": ["火力风暴潮"], "三月七": ["武器大师"]} and "清掉" not in text
    kept, _ = drop(0.389, 0.372, SimpleNamespace(zone="front", index=0, name="飞霄", empty=False))
    assert kept == {"三月七": ["武器大师"]}
    assert drop(0.700, 0.500)[0] == {}


def test_simple_equipment_labeled_in_state():
    """已穿装备里把简易装备标成「(简易)」,合成成进阶装备后不再标。"""
    book = RunLedger(simple_items={"幸运星", "光能电池"})
    book.equip("大黑塔", "幸运星")
    book.equip("大黑塔", "高周波电锯")
    assert "- 大黑塔:幸运星(简易)、高周波电锯" in book.render_state()
    assert book.equipped["大黑塔"] == ["幸运星", "高周波电锯"]
    book.equip("大黑塔", "光能电池", combine=lambda a, b: "冷笑话引擎" if {a, b} == {"幸运星", "光能电池"} else None)
    assert "- 大黑塔:冷笑话引擎、高周波电锯" in book.render_state()
    assert "(简易)" not in book.render_state()


def test_history_line_keeps_summary():
    from cwagent.orchestrator.loop import _tail

    ops = "买商店1号;" * 200
    assert len(_tail(ops, 100)) == 100 and _tail("短", 100) == "短"
    assert MAX_LINE >= 600


def test_close_episode_keeps_summary_with_long_ops(tmp_path):
    """Codex 2026-11-16 复现:操作和阵容很长时,整条截到 600 字把末尾的回合小结截没了。
    2026-12-06 起有小结的备战回合不附操作流水;没写小结时才记操作,超长只截操作。"""
    from cwagent.brain.screen_agent import Episode
    from cwagent.orchestrator.loop import Runner, Trace

    from .test_loop import FakeBrain

    r = Runner(None, FakeBrain({}), Trace(tmp_path / "run"), ocr=object(), log=lambda m: None, settle=False)
    r.episode = Episode(id=1, key=("prepare", "1-3"), screen="prepare", node="1-3", role="tactical", max_turns=4)
    r.episode.done = [f"买商店{i % 5 + 1}号:成功,花了 3 金币" for i in range(60)]
    r.episode.summary = "这一回合补前台,下回合升 5 级"
    r.ledger.node("1-3").lineup = "前台 " + "、".join(["景元"] * 30)
    r.close_episode()
    line = r.ledger.history[-1]
    assert line.endswith("小结:这一回合补前台,下回合升 5 级") and "操作" not in line and "阵容:前台 景元" in line
    r.episode = Episode(id=2, key=("prepare", "1-4"), screen="prepare", node="1-4", role="tactical", max_turns=4)
    r.episode.done = [f"买商店{i % 5 + 1}号:成功,花了 3 金币" for i in range(60)]
    r.episode.analysis = "补前台"
    r.ledger.node("1-4").lineup = "前台 " + "、".join(["景元"] * 30)
    r.close_episode()
    line = r.ledger.history[-1]
    assert len(line) <= MAX_LINE and line.endswith("判断:补前台") and "操作:…" in line


def test_hack_replace_takes_old_mod_off(tmp_path):
    """改选骇入效果(「确认更换」)时银狼身上原来的骇客改件被换下,新的进装备栏(2026-11-19 那局 1-8、3-2)。"""
    from cwagent.brain.screen_agent import Episode
    from cwagent.orchestrator.loop import Runner, Trace

    from .test_loop import FakeBrain

    r = Runner(None, FakeBrain({}), Trace(tmp_path / "run"), ocr=object(), log=lambda m: None, settle=False)
    for item in ("骇客改件", "折叠小刀"):
        r.ledger.equip("银狼LV.999", item)
    r.episode = Episode(id=1, key=("hack", "1-1"), screen="hack", node="1-1", role="chooser", max_turns=4)
    r.episode.done = ["点击「数据拷贝仪LV.1」", "点击「确认选择」"]
    r.close_episode()
    assert r.ledger.equipped["银狼LV.999"] == ["骇客改件", "折叠小刀"]      # 首次选择不动
    r.episode = Episode(id=2, key=("hack", "1-8"), screen="hack", node="1-8", role="chooser", max_turns=4)
    r.episode.done = ["点击「数据拷贝仪LV.2」", "点击「确认更换」"]
    r.close_episode()
    assert r.ledger.equipped["银狼LV.999"] == ["折叠小刀"]


def test_drag_item_clears_target_equipment(tmp_path):
    from cwagent.brain.screen_agent import Action
    from cwagent.orchestrator.loop import Runner, Trace
    from cwagent.vision.board import Slot
    from cwagent.vision.items import Item

    from .test_loop import FakeBrain

    class Dev:
        def drag(self, *a, **k):
            pass

    r = Runner(Dev(), FakeBrain({}), Trace(tmp_path / "run"), ocr=object(), log=lambda m: None, settle=False)
    r._items = [Item(1, 350101, "拆装扳手", 2, 0.961, 0.152, 0.9), Item(2, 350105, "员工投影仪", 1, 0.921, 0.152, 0.9)]
    r._board = [Slot("front", 0, 0.41, 0.45, name="景元", score=0.9, stars=1),
                Slot("front", 1, 0.47, 0.45, name="白露", score=0.9, stars=1)]
    r.ledger.equip("景元", "引擎")
    r.ledger.equip("白露", "花")
    text = r._raw(Action(type="drag", x=0.961, y=0.152, x2=0.41, y2=0.45), [])
    assert text.startswith("把道具「拆装扳手」拖到 前台1号 景元") and list(r.ledger.equipped) == ["白露"]
    text = r._raw(Action(type="drag", x=0.921, y=0.152, x2=0.47, y2=0.45), [])
    assert "员工投影仪" in text and list(r.ledger.equipped) == ["白露"]   # 投影仪不动装备

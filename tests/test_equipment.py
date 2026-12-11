import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action
from cwagent.capture import Frame
from cwagent.knowledge.equipment import EquipmentBook
from cwagent.orchestrator import prepare as prep
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.orchestrator.prepare import PrepareExecutor, _shift
from cwagent.vision.equipment import EquipmentReader, Item, cell_center, format_items
from cwagent.vision.ocr import TextBox


def icon(seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    block = rng.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    return Image.fromarray(block).resize((128, 128), Image.NEAREST)


@pytest.fixture
def templates(tmp_path):
    d = tmp_path / "equipment"
    d.mkdir()
    icon(1).save(d / "1.png")
    icon(2).save(d / "2.png")
    icon(3).save(d / "3.png")
    icon(3).save(d / "4.png")          # 特权版和普通版图标一样
    return d, {"1": "轮滑鞋", "2": "红钻", "3": "反重力皮靴", "4": "反重力皮靴·特权"}


def screen(*seeds: int) -> Image.Image:
    """假装备栏:每件装备和游戏里一样套一个 70x70 的方框(有没有东西靠方框判断)。"""
    from PIL import ImageDraw

    img = Image.new("RGB", (1920, 1080), (60, 20, 40))
    draw = ImageDraw.Draw(img)
    for n, seed in enumerate(seeds, start=1):
        x, y = cell_center(n)
        cx, cy = round(x * 1920), round(y * 1080)
        draw.rectangle((cx - 35, cy - 35, cx + 34, cy + 34), fill=(20, 20, 30), outline=(170, 170, 190), width=2)
        img.paste(icon(seed).resize((58, 58)), (cx - 29, cy - 29))
    return img


def test_reader(templates):
    d, names = templates
    r = EquipmentReader(d, names)
    items = r.read(screen(1, 3, 2))
    assert [i.name for i in items] == ["轮滑鞋", "反重力皮靴", "红钻"]   # 特权版图标相同,报普通版
    assert r.read(screen()) == []


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "k.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE equipment (id TEXT, name TEXT, summary TEXT)")
    con.execute("CREATE TABLE recipes (product_id TEXT, a_id TEXT, b_id TEXT, craft_id TEXT)")
    con.execute("CREATE TABLE guides (data TEXT)")
    for i, n, c in (("1", "轮滑鞋", "简易装备"), ("2", "红钻", "钻石"), ("3", "反重力皮靴", "进阶装备"),
                    ("5", "奇兽花园星徽", "星徽")):
        con.execute("INSERT INTO equipment VALUES (?, ?, ?)", (i, n, json.dumps({"category": c})))
    con.execute("INSERT INTO recipes VALUES ('3', '1', '1', NULL)")
    con.execute("INSERT INTO recipes VALUES ('5', '2', '1', NULL)")
    front = [{"name": "阿格莱雅", "equipment": ["反重力皮靴", "反螺旋舞步"]}]
    for uses, back in ((100, []), (5, [{"name": "银狼"}])):     # 最终阵容不同(一样的只算一篇)
        con.execute("INSERT INTO guides VALUES (?)",
                    (json.dumps({"use_count": uses, "final_board": {"front": front, "back": back}}),))
    con.commit()
    con.close()
    return path


def test_book_combos_and_advice(db):
    book = EquipmentBook(db)
    items = [Item(1, 0, 0, "1", "轮滑鞋"), Item(2, 0, 0, "1", "轮滑鞋"), Item(3, 0, 0, "2", "红钻")]
    assert book.combos(items) == [(1, 2, "反重力皮靴"), (1, 3, "奇兽花园星徽")]
    text, names = book.describe(items, ["阿格莱雅", "银狼"])
    assert "1号+2号 → 反重力皮靴(进阶装备)" in text and "阿格莱雅" not in text   # 常配装备改成 lookup 查
    assert "3号 红钻 (0.000,0.000)" in text      # 每件带坐标:道具(冶金炉等)拖到装备上时的终点
    assert book.advice(["阿格莱雅", "银狼"]) == ["- 阿格莱雅:反重力皮靴、反螺旋舞步(出现在 2 篇攻略的最终阵容里)"]
    assert names == ["轮滑鞋", "轮滑鞋", "红钻", "反重力皮靴", "奇兽花园星徽"]


class Bag:
    """假装备栏:executor 每次 read 都返回当前的物品;device 的拖动和点击改变它。"""

    def __init__(self, names):
        self.names, self.confirm = list(names), None

    def read(self, image):
        return [Item(n, *cell_center(n), str(n), name) for n, name in enumerate(self.names, start=1)]


class Dev:
    def __init__(self, bag):
        self.bag, self.actions = bag, []

    def grab(self):
        return Frame(image=Image.new("RGB", (1920, 1080)), timestamp=0)

    def drag(self, x1, y1, x2, y2, *, duration=0.4, hold=0.0):
        self.actions.append(("drag", round(x2, 3), round(y2, 3)))
        idx = {cell_center(n): n for n in range(1, len(self.bag.names) + 1)}
        a, b = idx.get((x1, y1)), idx.get((x2, y2))
        if a and b:                                   # 拖到另一件上:等确认
            self.bag.confirm = (a, b)
        elif a:                                       # 拖给角色
            self.bag.names.pop(a - 1)

    def click(self, x, y, *, button="left"):
        self.actions.append(("click", x, y))
        if self.bag.confirm:
            a, b = self.bag.confirm
            keep, gone = min(a, b), max(a, b)
            self.bag.names[keep - 1] = "反重力皮靴"
            self.bag.names.pop(gone - 1)
            self.bag.confirm = None


def test_executor_compose_then_equip(monkeypatch):
    bag = Bag(["轮滑鞋", "轮滑鞋", "红钻"])
    dev = Dev(bag)
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image: (0.948, 0.301) if bag.confirm else None)
    ex = PrepareExecutor(dev, lambda image: [], raw=lambda a, b: "", sleep=lambda s: None, equipment=bag)
    from cwagent.vision.board import Slot

    board = [Slot("front", 0, 0.3885, 0.372, "阿格莱雅", 1)]
    out = ex.run([Action(type="compose", item=2, onto=1), Action(type="equip", item=1, zone="front", index=1),
                  Action(type="equip", item=2, zone="front", index=1)], [], board)
    assert "合成了 反重力皮靴(现在是 1 号);装备栏现在是 1号 反重力皮靴" in out.results[0]
    # 合成后装备栏会重新排序,后面的装备操作先不做,让模型按新装备栏重新给编号
    assert "后面按编号的合成 / 装备先不做" in out.results[1] and len(out.results) == 2 and out.observe
    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], board)
    assert out.results == ["装备 1号 → 前台1号:反重力皮靴 给了 阿格莱雅"]
    assert out.equipped == [("阿格莱雅", "反重力皮靴")]


def test_equip_onto_simple_item_confirms_the_merge(monkeypatch):
    """角色身上已有简易装备,再装一件简易装备会弹合成确认框(维护者 2026-11-18):程序点 ✓,装备栏少一件。"""
    bag = Bag(["轮滑鞋", "红钻"])
    dev = Dev(bag)
    pending = {"merge": False}
    real_drag = dev.drag

    def drag(x1, y1, x2, y2, **kw):
        real_drag(x1, y1, x2, y2, **kw)
        pending["merge"] = True                       # 拖给角色后弹出「A + B = 成品」

    def click(x, y, *, button="left"):
        dev.actions.append(("click", x, y))
        pending["merge"] = False

    dev.drag, dev.click = drag, click
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image: (0.948, 0.301) if pending["merge"] else None)
    ex = PrepareExecutor(dev, lambda image: [], raw=lambda a, b: "", sleep=lambda s: None, equipment=bag)
    from cwagent.vision.board import Slot

    board = [Slot("front", 0, 0.3885, 0.372, "阿格莱雅", 1)]
    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], board)
    assert out.results == ["装备 1号 → 前台1号:轮滑鞋 给了 阿格莱雅,和身上的简易装备合成了(点了确认)"]
    assert ("click", 0.948, 0.301) in dev.actions and not pending["merge"]


def test_shift_indices():
    pending = [Action(type="equip", item=3, zone="front", index=1), Action(type="compose", item=1, onto=2)]
    _shift(pending, 2)
    # 还指着用掉那一格的,按眼前的装备栏算(那件已经没了,只可能是照着用掉之后的装备栏写的)
    assert pending[0].item == 2 and pending[1].item == 1 and pending[1].onto == 2


def executor(monkeypatch, bag, dev, book=None):
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image: (0.948, 0.301) if bag.confirm else None)
    ex = PrepareExecutor(dev, lambda image: [], raw=lambda a, b: "", sleep=lambda s: None, equipment=bag)
    ex.book = book
    return ex



def board():
    from cwagent.vision.board import Slot

    return [Slot("front", 0, 0.3885, 0.372, "阿格莱雅", 1), Slot("front", 1, 0.463, 0.372, "景元", 1)]


def test_equip_same_number_twice(monkeypatch):
    """2026-12-07 那局给同一个角色连装两件都写 1 号:第二次按眼前的装备栏算,不再报「已经用掉了」。"""
    bag = Bag(["轮滑鞋", "红钻"])
    ex = executor(monkeypatch, bag, Dev(bag))
    out = ex.run([Action(type="equip", item=1, zone="front", index=1),
                  Action(type="equip", item=1, zone="front", index=2)], [], board())
    assert out.results == ["装备 1号 → 前台1号:轮滑鞋 给了 阿格莱雅", "装备 1号 → 前台2号:红钻 给了 景元"]


def test_equip_and_compose_by_name(db, monkeypatch):
    """按名字给装备:合成后装备栏重排也接着做(text 写成品名,程序按配方找材料)。"""
    bag = Bag(["红钻", "轮滑鞋", "轮滑鞋"])
    ex = executor(monkeypatch, bag, Dev(bag), EquipmentBook(db))
    ex.bag_seen = ["红钻"]                            # 模型看到的是拿武装箱之前的装备栏:按名字不受影响
    out = ex.run([Action(type="compose", text="反重力皮靴"),
                  Action(type="equip", text="反重力皮靴", zone="front", index=1),
                  Action(type="equip", text="红钻", zone="front", index=2)], [], board())
    assert out.results[0].startswith("合成「反重力皮靴」(轮滑鞋+轮滑鞋):合成了 反重力皮靴")
    assert out.results[1:] == ["装备「反重力皮靴」→ 前台1号:反重力皮靴 给了 阿格莱雅", "装备「红钻」→ 前台2号:红钻 给了 景元"]
    assert not out.observe and bag.names == []
    out = ex.run([Action(type="equip", text="生命之花", zone="front", index=1)], [], board())
    assert out.results[0].startswith("装备「生命之花」→ 前台1号:装备栏里没有「生命之花」")


def test_compose_missing_materials(db, monkeypatch):
    bag = Bag(["轮滑鞋", "红钻"])
    ex = executor(monkeypatch, bag, Dev(bag), EquipmentBook(db))
    out = ex.run([Action(type="compose", text="反重力皮靴")], [], board())
    assert "装备栏里凑不齐「反重力皮靴」的材料(轮滑鞋+轮滑鞋)" in out.results[0]


def test_unrecognized_product_named_by_recipe(db, monkeypatch):
    """合成出的星徽图标认不出时按配方推断名字,装上后算进穿戴记录(星徽才能算进羁绊)。"""
    bag = Bag(["红钻", "轮滑鞋"])
    dev = Dev(bag)
    real_click = dev.click

    def click(x, y, *, button="left"):
        merging = bag.confirm
        real_click(x, y, button=button)
        if merging:
            bag.names[0] = None                       # 成品图标认不出
    dev.click = click
    ex = executor(monkeypatch, bag, dev, EquipmentBook(db))
    out = ex.run([Action(type="compose", item=1, onto=2), Action(type="equip", item=1, zone="front", index=1)],
                 [], board())
    assert "合成了 奇兽花园星徽(现在是 1 号,图标没认出,按配方推断)" in out.results[0]
    out = ex.run([Action(type="equip", text="奇兽花园星徽", zone="front", index=1)], [], board())
    assert out.results == ["装备「奇兽花园星徽」→ 前台1号:奇兽花园星徽 给了 阿格莱雅"]
    assert out.equipped == [("阿格莱雅", "奇兽花园星徽")] and ex.unknown_names == []


def test_take_then_equip_number_one(monkeypatch):
    """装备栏原来是空的,拿了一个箱子后只有 1 件:编号 1 只能是它,不用停下重给编号。"""
    bag = Bag(["光能电池"])
    ex = executor(monkeypatch, bag, Dev(bag))
    ex.bag_seen = []
    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], board())
    assert out.results == ["装备 1号 → 前台1号:光能电池 给了 阿格莱雅"]
    bag = Bag(["光能电池", "轮滑鞋"])
    ex = executor(monkeypatch, bag, Dev(bag))
    ex.bag_seen = []
    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], board())
    assert "装备栏和你给编号时不一样了" in out.results[0] and "text 写装备名" in out.results[0]


def test_privilege_v_mark(templates):
    from PIL import ImageDraw

    d, names = templates
    r = EquipmentReader(d, names)
    img = screen(1, 3)
    x, y = cell_center(2)
    cx, cy = round(x * 1920), round(y * 1080)
    draw = ImageDraw.Draw(img)
    draw.line((cx + 17, cy + 16, cx + 23, cy + 29, cx + 30, cy + 16), fill=(235, 245, 255), width=3)   # 右下角的 V
    items = r.read(img)
    assert [(i.name, i.privileged) for i in items] == [("轮滑鞋", False), ("反重力皮靴", True)]
    assert not any(i.scripted for i in items)


def test_recipe_lookup_without_guides(tmp_path, db):
    r = Runner(None, object(), Trace(tmp_path / "run"), ocr=object(), settle=False, equipment=EquipmentBook(db))
    out = r.lookup("recipe", "反重力皮靴、奇兽花园星徽 没有这件装备")
    assert "反重力皮靴 = 轮滑鞋 + 轮滑鞋" in out
    assert "奇兽花园星徽 = 红钻 + 轮滑鞋" in out
    assert "没有这件装备:知识库未收录合成配方" in out


PANEL = [("简易武装箱", 0.535, 0.056), ("请选择1个", 0.535, 0.091), ("以太钻头", 0.308, 0.309), ("折叠小刀", 0.460, 0.310),
         ("量产型装甲", 0.611, 0.310), ("幸运星", 0.762, 0.310), ("查看详情", 0.314, 0.363), ("开启", 0.228, 0.870)]


def tb(items):
    return [TextBox(t, x, y, 0.05, 0.02, 0.9) for t, x, y in items]


def test_item_slots_and_panel():
    from cwagent.vision.boxes import item_slots, read_panel

    assert item_slots(tb(PANEL)) == [1]
    title, options = read_panel(tb(PANEL))
    assert title == "简易武装箱" and [o.text for o in options] == ["以太钻头", "折叠小刀", "量产型装甲", "幸运星"]
    assert read_panel(tb([("开启", 0.228, 0.87)])) is None


class BoxGame:
    """假游戏:点道具弹出选择面板,点空白处收起,点选项拿走。"""

    def __init__(self):
        self.panel, self.taken, self.actions = False, None, []

    def grab(self):
        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    def click(self, x, y, *, button="left"):
        self.actions.append((round(x, 3), round(y, 3)))
        if not self.panel and abs(x - 0.2285) < 0.01:
            self.panel = True
        elif self.panel and (x, y) == (0.75, 0.5):
            self.panel = False
        elif self.panel and y < 0.3:
            self.taken = next(t for t, px, _ in PANEL[2:6] if abs(px - x) < 0.01)
            self.panel = False

    def ocr(self, image):
        return tb(PANEL if self.panel else [p for p in PANEL if p[0] == "开启"] if not self.taken else [])


def test_peek_and_take_items():
    from cwagent.vision.board import Slot

    game = BoxGame()
    ex = PrepareExecutor(game, game.ocr, raw=lambda a, b: "", sleep=lambda s: None)
    board = [Slot("bench", 0, 0.2285, 0.845, "道具(可开启)", None, 0.66), Slot("bench", 1, 0.2935, 0.845, "花火", None, 0.9, 1)]
    out = ex.run([Action(type="move", zone="bench", index=1, to_zone="back", to_index=1),
                  Action(type="open", zone="bench", index=1), Action(type="take", zone="bench", index=2, text="幸运星"),
                  Action(type="take", zone="bench", index=1, text="幸运星")], [], board)
    assert "是道具,不是角色" in out.results[0]
    assert out.results[1].endswith("简易武装箱,可选 以太钻头、折叠小刀、量产型装甲、幸运星(没选,道具留着)")
    assert out.seen == {1: ("简易武装箱", ["以太钻头", "折叠小刀", "量产型装甲", "幸运星"])}
    assert "不是可开启的道具" in out.results[2]
    assert out.results[3].endswith("拿到 幸运星(来自简易武装箱)") and out.taken == [1] and game.taken == "幸运星"


def test_with_boxes_example(db):
    """维护者的例子:手里有折叠小刀,箱子里有幸运星 → 能凑成高周波电锯。"""
    con = sqlite3.connect(db)
    for i, n, c in (("6", "幸运星", "简易装备"), ("7", "折叠小刀", "简易装备"), ("8", "高周波电锯", "进阶装备")):
        con.execute("INSERT INTO equipment VALUES (?, ?, ?)", (i, n, json.dumps({"category": c})))
    con.execute("INSERT INTO recipes VALUES ('8', '6', '7', NULL)")
    con.commit()
    con.close()
    book = EquipmentBook(db)
    items = [Item(1, 0, 0, "7", "折叠小刀")]
    boxes = {1: ("简易武装箱", ["以太钻头", "折叠小刀", "量产型装甲", "幸运星"])}
    lines = book.with_boxes(items, boxes)
    assert "高周波电锯(进阶装备) = 折叠小刀(装备栏1号)+ 幸运星(备战席1号的简易武装箱)" in lines
    text, names = book.describe(items, [], boxes)
    assert "先留着" in text and "高周波电锯" in names


def test_compose_confirm_retry_then_cancel(monkeypatch):
    """确认框点不下去时重试,最后点 ✗ 取消,不能把它留在屏幕上。"""
    bag = Bag(["轮滑鞋", "轮滑鞋"])

    class Stuck(Dev):
        def click(self, x, y, *, button="left"):
            self.actions.append(("click", round(x, 3), round(y, 3)))
            if abs(x - (0.948 - 115 / 1920)) < 0.001:   # 点了 ✗
                self.bag.confirm = None

    dev = Stuck(bag)
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image: (0.948, 0.301) if bag.confirm else None)
    ex = PrepareExecutor(dev, lambda image: [], raw=lambda a, b: "", sleep=lambda s: None, equipment=bag)
    out = ex.run([Action(type="compose", item=2, onto=1), Action(type="ready")], [], None)
    clicks = [a for a in dev.actions if a[0] == "click"]
    assert len(clicks) == 4 and clicks[-1][1] == round(0.948 - 115 / 1920, 3)   # 3 次 ✓ + 1 次 ✗
    assert out.results == ["合成装备 2号 + 1号:合成确认点不下去,已取消"] and bag.confirm is None


def test_role_description_has_position_and_carry_stats(tmp_path):
    from cwagent.knowledge.index import NameIndex

    path = tmp_path / "k.sqlite"
    con = sqlite3.connect(path)
    for kind in ("portals", "augments", "spotlights", "companions", "equipment", "traits"):
        con.execute(f"CREATE TABLE {kind} (name TEXT, data TEXT)")
    con.execute("CREATE TABLE roles (name TEXT, data TEXT)")
    con.execute("CREATE TABLE guides (data TEXT)")
    role = {"cost": 3, "position": "前后台", "tags": ["辅助"], "traits": [{"name": "开拓银轨"}],
            "skills": [{"position": "前台", "name": "人气主播", "tags": ["辅助"], "stars": [{"desc": "让队友再放一次终结技"}]}]}
    con.execute("INSERT INTO roles VALUES ('开拓者', ?)", (json.dumps(role),))
    board = {"front": [{"name": "开拓者", "carry": False}], "back": []}
    con.execute("INSERT INTO guides VALUES (?)", (json.dumps({"carries": ["阿格莱雅"], "final_board": board,
                                                             "use_count": 1}),))
    con.commit()
    con.close()
    text = NameIndex(path).link(["开拓者"])[0].text
    assert "定位 辅助" in text and "「人气主播」〔辅助〕" in text and "攻略:终阵1篇(0主C),全前台" in text
    assert "攻略:" not in NameIndex(path, guide_stats=False).link(["开拓者"])[0].text   # 关掉攻略时不带


def test_role_stats_position_and_partners(tmp_path):
    """攻略统计(维护者 2026-11-19):前后台、主 C 配的辅助、辅助跟的主 C;身份不常见时不列搭配。
    只算攻略池里的,不再给按使用次数算的热度(2026-12-11)。"""
    from cwagent.knowledge.index import role_stats
    from cwagent.knowledge.pool import GuidePool, Pick, PoolFile

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE guides (data TEXT)")

    def guide(gid, use, front, back, carries, early=()):
        board = {"front": [{"name": n} for n in front], "back": [{"name": n} for n in back]}
        con.execute("INSERT INTO guides VALUES (?)", (json.dumps({
            "id": gid, "use_count": use, "carries": carries, "final_board": board,
            "example_boards": {"early": {"front": list(early), "back": []}}}),))

    guide("a", 900, ["那刻夏", "花火"], ["星期日"], ["那刻夏"])
    guide("b", 100, ["那刻夏", "花火"], ["刻律德菈"], ["那刻夏"])
    guide("c", 0, ["黄泉", "花火"], ["星期日"], ["黄泉"], early=["桂乃芬"])
    guide("d", 99999, ["帕姆王"], [], ["帕姆王"])                 # 不在池里:不算
    for i in range(8):                                             # 池里够多篇,不用自动筛选兜底
        guide(f"x{i}", 1, [f"填充{i}"], [], [f"填充{i}"])
    pool = GuidePool(tmp_path / "g.yaml", tmp_path / "l.yaml")
    pool.public_path.write_text(PoolFile(pool=[Pick(g) for g in "abc"] + [Pick(f"x{i}") for i in range(8)]).dump(),
                                encoding="utf-8")
    stats = role_stats(con, pool)
    assert stats["那刻夏"] == "攻略:终阵2篇(2主C),全前台,主C配花火/星期日/刻律德菈"
    assert "全前台" in stats["花火"] and "辅助配那刻夏/黄泉" in stats["花火"] and "主C配" not in stats["花火"]
    assert "热度" not in stats["花火"] and "帕姆王" not in stats
    assert stats["黄泉"] == "攻略:终阵1篇(1主C),全前台"                  # 只有 1 篇,不够列搭配
    assert stats["桂乃芬"] == "攻略:前中1篇(仅过渡)"


def test_privilege_detected_by_v_shape_not_bright_pixels():
    """特权判定按 card-border-5-b 里那个白色 V 的形状做掩码:边框的渐变色不算(维护者 2026-11-16 发现
    特权只是套了一层带 V 的边框,图标本体和普通版同一张)。"""
    import numpy as np

    from cwagent.vision.equipment import EquipmentReader

    cell = np.zeros((70, 70, 3), np.uint8)
    cell[EquipmentReader._v_mask((70, 70))] = 255          # 画一个白 V
    assert EquipmentReader.has_v(cell)
    assert not EquipmentReader.has_v(np.zeros((70, 70, 3), np.uint8))
    for border in ((0x34, 0xEA, 0xE5), (0xFE, 0xE1, 0x8C)):   # 边框的青蓝、金色渐变
        tinted = np.zeros((70, 70, 3), np.uint8)
        tinted[EquipmentReader._v_mask((70, 70))] = border
        assert not EquipmentReader.has_v(tinted)


def test_compose_confirm_multiscale():
    """合成确认的 ✓ 用多尺度匹配:界面缩放一点也要认得出(2026-11-16 两次合成都没弹出确认,误报「不能合成」)。"""
    from PIL import Image

    from cwagent.vision.equipment import CONFIRM, find_compose_confirm

    icon = Image.open(CONFIRM).convert("RGB")
    for scale in (1.0, 0.85, 1.15):
        w, h = int(icon.width * scale), int(icon.height * scale)
        screen = Image.new("RGB", (1920, 1080), (40, 40, 60))
        screen.paste(icon.resize((w, h)), (1800, 700))
        at = find_compose_confirm(screen)
        assert at is not None and at[0] > 0.9 and at[1] > 0.6
    assert find_compose_confirm(Image.new("RGB", (1920, 1080), (40, 40, 60))) is None


def test_two_simple_items_on_a_role_merge(db):
    """角色身上已有一件简易装备,再装一件就会合成进阶装备(维护者 2026-11-18),记录里也记成合成后的那件。"""
    from cwagent.brain.ledger import RunLedger

    book = EquipmentBook(db)
    assert book.merge("轮滑鞋", "轮滑鞋") == "反重力皮靴"
    assert book.merge("轮滑鞋", "红钻") is None and book.merge("反重力皮靴", "轮滑鞋") is None
    ledger = RunLedger()
    ledger.equip("景元", "反重力皮靴", book.merge)
    ledger.equip("景元", "轮滑鞋", book.merge)
    assert ledger.equipped["景元"] == ["反重力皮靴", "轮滑鞋"]          # 进阶 + 简易不合成
    ledger.equip("景元", "轮滑鞋", book.merge)
    assert ledger.equipped["景元"] == ["反重力皮靴", "反重力皮靴"]      # 第二件简易装备和身上那件合成


# ---------------------------------------------------------------- 实机装备栏(右侧 1720~1920、170~700 像素的截取)
REAL = Path(__file__).parent / "fixtures" / "equipment"
REAL_NAMES = {"350208": "光能电池", "350203": "和平手枪", "350202": "折叠小刀", "47030205": "杀红眼", "35030203": "武器大师",
              "47030307": "斩首行动", "355200202": "持续伤害星徽", "35030506": "痛觉阻断芯片", "35030608": "光能盾牌",
              "350201": "轮滑鞋", "350207": "以太钻头", "350602": "蓝钻", "35030808": "永动机", "355200802": "反击星徽",
              "47030101": "反重力皮靴", "355100902": "小小巨人星徽", "355100302": "幻月游戏星徽", "355200602": "召唤星徽",
              "355200902": "能量星徽", "355200502": "击破星徽"}


def real_bar(name: str) -> Image.Image:
    img = Image.new("RGB", (1920, 1080), (0, 0, 0))
    img.paste(Image.open(REAL / name).convert("RGB"), (1720, 170))
    return img


@pytest.mark.parametrize("name, count", [("scripted-5.jpg", 5), ("scripted-first.jpg", 3), ("emblem-1.jpg", 1),
                                         ("empty-curtain.jpg", 0), ("empty-stars.jpg", 0)])
def test_real_bar_occupancy(tmp_path, name, count):
    """有没有东西看方框,和认不认得出无关:没有模板时照样数对件数,空格(幕布、星空背景)不算。
    骇客改件按角标认,不靠模板。"""
    items = EquipmentReader(tmp_path, {}).read(real_bar(name))
    assert [i.index for i in items] == list(range(1, count + 1)) and all(i.name is None or i.hacked for i in items)


def test_scripted_equipment_in_first_slot():
    """2026-11-18 那局 1-9:开出星核猎手发的剧本装备(武器大师,右下角带羁绊角标)排到第 1 格,
    原来读到它就停,整个装备栏成了「空」、合成被误报没成功。第 3 格是骇客改件(破解芯片LV.1)。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES)
    assert [i.name for i in r.read(real_bar("scripted-first.jpg"))] == ["武器大师", "斩首行动", "骇客改件"]
    items = r.read(real_bar("scripted-5.jpg"))
    assert [i.name for i in items] == ["光能电池", "和平手枪", "折叠小刀", "杀红眼", "骇客改件"]   # 第 5 格炫酷墨镜LV.1
    assert [i.scripted for i in items] == [False, False, False, True, False]
    assert [i.hacked for i in items] == [False, False, False, False, True]
    assert [i.name for i in r.read(real_bar("emblem-1.jpg"))] == ["持续伤害星徽"]    # 星徽图标铺满整格


def test_emblems_told_apart_by_inner_symbol():
    """星徽外框都一样:2026-12-07 那局 2-2、2-7 合出的小小巨人星徽整张比 0.80,幻月游戏、召唤星徽 0.73,
    差距不到 0.1 报了「认不出」,星徽也没算进羁绊。前几名都是星徽时只比中间的符号。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES)
    assert [i.name for i in r.read(small_bar("emblem-little-giant.png"))] == ["小小巨人星徽"]
    assert [i.name for i in r.read(real_bar("emblem-little-giant-1080.jpg"))] == ["小小巨人星徽"]   # 录像里的原尺寸画面
    assert [i.name for i in r.read(real_bar("emblem-1.jpg"))] == ["持续伤害星徽"]


def test_scripted_boots():
    img = Image.new("RGB", (960, 540))
    img.paste(Image.open(REAL / "scripted-boots.png"), (860, 85))
    r = EquipmentReader(REAL / "templates", REAL_NAMES, {"47030101": "进阶装备"})
    items = r.read(img)
    assert [(i.name, i.scripted, i.privileged) for i in items] == [("反重力皮靴", True, False)]
    assert format_items(items) == "1号 反重力皮靴(星核猎手剧本装备)"


def test_aha_equipment_is_not_privileged():
    """欢愉的阿哈装备右下角是粉色面具角标,原来被当成特权的 V(2026-11-19 那局 2-5 以太钻头、3-2 轮滑鞋)。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES, {"350207": "简易装备", "350201": "简易装备"})
    for fixture, name in (("aha-drill.png", "以太钻头"), ("aha-skates.png", "轮滑鞋")):
        img = Image.new("RGB", (960, 540))
        img.paste(Image.open(REAL / fixture), (860, 85))
        items = r.read(img)
        assert [(i.name, i.aha, i.scripted, i.privileged) for i in items] == [(name, True, False, False)]
        assert format_items(items) == f"1号 {name}(阿哈装备)"
    img = Image.new("RGB", (960, 540))
    img.paste(Image.open(REAL / "scripted-boots.png"), (860, 85))
    assert [(i.aha, i.scripted) for i in r.read(img)] == [(False, True)]       # 剧本装备的角标不算阿哈


def small_bar(name: str) -> Image.Image:
    img = Image.new("RGB", (960, 540))
    img.paste(Image.open(REAL / name), (860, 85))
    return img


def test_hack_mods():
    """银狼骇入效果选出来的骇客改件:官方装备数据里没有,按右下角的银狼徽标认(2026-11-24 那局病毒防火墙LV.1
    一直报认不出、整局没穿)。数据拷贝仪LV.2、病毒防火墙LV.1、炫酷墨镜LV.3(橙底徽标)都取自实机。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES, {"350201": "简易装备", "350208": "简易装备"})
    items = r.read(real_bar("hack-copier.jpg"))
    assert [(i.name, i.hacked, i.privileged) for i in items] == [("骇客改件", True, False)]
    assert format_items(items) == "1号 骇客改件(拖给银狼LV.999才生效)"
    items = r.read(small_bar("hack-firewall.png"))
    assert [i.name for i in items] == ["轮滑鞋", "轮滑鞋", "光能电池", "骇客改件"]
    assert [i.hacked for i in items] == [False, False, False, True]
    assert [(i.name, i.hacked) for i in r.read(small_bar("hack-shades-lv3.png"))] == [("骇客改件", True)]
    for fixture in ("aha-drill.png", "aha-skates.png", "scripted-boots.png"):   # 别的角标不算
        assert not any(i.hacked for i in r.read(small_bar(fixture)))


def test_ledger_hack_mod_outside_three_slots():
    """骇客改件显示在银狼头像左上角,不占 3 件装备的位置;身上只有一件(2026-11-19 那局 1-8、3-2 截图)。"""
    from cwagent.brain.ledger import RunLedger

    ledger = RunLedger()
    for item in ("骇客改件", "折叠小刀", "斩首行动", "武器大师", "骇客改件"):
        ledger.equip("银狼LV.999", item)
    assert ledger.equipped["银狼LV.999"] == ["骇客改件", "折叠小刀", "斩首行动", "武器大师"]
    ledger.equip("银狼LV.999", "杀红眼")
    assert ledger.equipped["银狼LV.999"] == ["骇客改件", "斩首行动", "武器大师", "杀红眼"]

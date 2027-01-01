import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action, Episode
from cwagent.capture import Frame
from cwagent.knowledge.equipment import EquipmentBook
from cwagent.orchestrator import loop
from cwagent.orchestrator import prepare as prep
from cwagent.orchestrator.loop import Runner, Trace
from cwagent.orchestrator.prepare import PrepareExecutor, _shift
from cwagent.vision.equipment import EquipmentReader, Item, cell_center, format_items, grid_top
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


def screen(*seeds: int, top: int = 248) -> Image.Image:
    """假装备栏:每件装备和游戏里一样套一个 70x70 的方框(有没有东西靠方框判断)。"""
    from PIL import ImageDraw

    img = Image.new("RGB", (1920, 1080), (60, 20, 40))
    draw = ImageDraw.Draw(img)
    for n, seed in enumerate(seeds, start=1):
        x, y = cell_center(n, top)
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


TRACKING = TextBox("装备追踪中", 0.93, 0.115, 0.06, 0.02, 0.9)


def test_tracking_banner_shifts_the_bar_down(templates):
    """游戏里追踪了装备时右上角出现「装备追踪中」,装备栏整体下移约 23 像素(M7A;issue #6 原来读成空)。"""
    from cwagent.vision.annotate import annotate
    from cwagent.vision.equipment import ROW_Y, TRACKING_ROW_Y

    d, names = templates
    banner = [TRACKING]
    assert grid_top(banner) == TRACKING_ROW_Y and grid_top([]) == ROW_Y
    assert grid_top([TextBox("装备追踪中", 0.5, 0.5, 0.06, 0.02, 0.9)]) == ROW_Y   # 别处(角色详情)的同名文字不算
    shifted = screen(1, 3, 2, top=TRACKING_ROW_Y)
    r = EquipmentReader(d, names)
    assert [i.name for i in r.read(shifted)] == ["轮滑鞋", "反重力皮靴", "红钻"]   # 漏读追踪文字时靠边框定位
    assert r.top == TRACKING_ROW_Y
    r.top = grid_top(banner)
    items = r.read(shifted)
    assert [i.name for i in items] == ["轮滑鞋", "反重力皮靴", "红钻"]
    assert round(items[0].y * 1080) == TRACKING_ROW_Y
    _, marks = annotate(shifted, [], screen="prepare", equipment=items, equipment_top=r.top)
    assert round(marks[0].y * 1080) == TRACKING_ROW_Y
    assert [i.name for i in r.read(screen(1))] == ["轮滑鞋"] and r.top == ROW_Y


@pytest.mark.parametrize("top,tracking,wait_camera", [
    pytest.param(271, False, False, id="missed-text"),
    pytest.param(294, True, False, id="extra-row"),
    pytest.param(271, True, True, id="new-frame"),
])
def test_prepare_reads_and_marks_current_equipment_bar(tmp_path, db, templates, monkeypatch, top, tracking, wait_camera):
    """模拟追踪文字漏读、多下移一行、等镜头到位后才读到追踪文字。第二行高度仅为测试输入。"""
    from .test_loop import FakeBrain

    book = EquipmentBook(db)
    directory, _ = templates
    monkeypatch.setattr(loop.paths, "templates_dir", lambda: directory.parent)
    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    base = tb([("备战阶段", 0.159, 0.065), ("3-5", 0.159, 0.10), ("商店", 0.845, 0.909)])
    current = screen(1, 3, 2, top=top)
    control = book.reader(directory)
    control.top = top
    expected = ["轮滑鞋", "反重力皮靴", "红钻"]
    assert [i.name for i in control.read(current)] == expected
    boxes = base + tb([("前台区域", 0.5, 0.292)]) + ([TRACKING] if tracking else [])
    first = screen(1, 3, 2) if wait_camera else current
    frames = iter([first, current])
    device = SimpleNamespace(grab=lambda: Frame(next(frames, current), 0))

    def ocr(image, region=None):
        if image is current:
            return boxes
        if image is first:   # 商店已收起,镜头还在展开时的位置
            return base + tb([("前台区域", 0.5, 0.385)])
        return []

    runner = Runner(device, FakeBrain({"prepare": [[]]}), Trace(tmp_path / "run"), ocr=ocr, equipment=book, settle=False)
    runner.episode = Episode(id=1, key=("prepare", "3-5"), screen="prepare", node="3-5", role="tactical", max_turns=3)
    assert runner.step(1) == "prepare"
    assert runner.prepare.bag_seen == expected
    marks = {m.label: m for m in runner._vision_marks.values()}
    assert abs(marks["装备1"].y * 1080 - top) <= 2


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
    assert "1号+2号 → 反重力皮靴(进阶装备)" in text
    assert "3号 红钻 (0.000,0.000)" in text      # 每件带坐标:道具(冶金炉等)拖到装备上时的终点
    # 场上角色的攻略常配装备随装备栏附上(带篇数);攻略里没配装备的银狼不列
    assert book.advice(["阿格莱雅", "银狼"]) == ["- 阿格莱雅(终阵 2 篇,其中 2 篇配了装备):反重力皮靴 2、反螺旋舞步 2"]
    assert "- 阿格莱雅(终阵 2 篇,其中 2 篇配了装备):反重力皮靴 2、反螺旋舞步 2" in text and "银狼" not in text
    assert names == ["轮滑鞋", "轮滑鞋", "红钻", "反重力皮靴", "奇兽花园星徽"]   # 常配装备不附效果描述
    text, _ = book.describe(items, [])           # 关掉攻略时调用方传空
    assert "攻略" not in text and "阿格莱雅" not in text


@pytest.mark.parametrize("mode,guides", [("external", True), ("openai", True), ("external", False)])
def test_equipment_stats_delivery(db, tmp_path, mode, guides):
    from cwagent.brain.screen_agent import ScreenAgent
    from cwagent.config import ModelEndpoint
    from cwagent.vision.board import Slot

    from .test_ledger_current import Index, episode

    brain = ScreenAgent(ModelEndpoint(name="m", format=mode), Index(), [], "")
    board = [Slot("front", 0, 0.41, 0.45, name="阿格莱雅", score=0.9, stars=1)]
    portraits = SimpleNamespace(counts={}, read=lambda *a, **kw: board)
    runner = Runner(None, brain, Trace(tmp_path / "run"), ocr=lambda img: [], equipment=EquipmentBook(db),
                    portraits=portraits, guides=object() if guides else None)
    runner.equipment_reader = SimpleNamespace(read=lambda image: [])
    img = screen()
    hints, _, names = runner.perceive(img, [], "1-1")
    ep = episode(1, "prepare")
    ep.annotation = "## 截图标号\n1=出战"
    first, _ = brain.opening(ep, [], ledger=runner.ledger, hints=hints, names=names)
    row = "阿格莱雅(终阵 2 篇,其中 2 篇配了装备)"
    assert first.count(row) == int(guides)
    ep.annotation = "## 截图标号\n1=确认"
    hints, _, names = runner.perceive(img, [], "1-1")
    second, _ = brain.observation(ep, [], [], screen="prepare", hints=hints, names=names)
    assert "1=确认" in second and "装备栏(右上角" in second
    assert second.count(row) == int(guides and mode == "openai")
    assert ep.snapshot.count(row) == int(guides)
    if mode == "external" and guides:
        runner.ledger.add_equipment_stats(["- 新角色(终阵 1 篇,其中 1 篇配了装备):红钻 1"])
        third, _ = brain.observation(ep, [], [], screen="prepare", hints=hints, names=names)
        assert third.count("红钻 1") == 1 and row not in third and "已移除" not in third
        assert ep.snapshot.count("红钻 1") == ep.snapshot.count(row) == 1
        next_ep = episode(2, "prepare")
        opening, _ = brain.opening(next_ep, [], ledger=runner.ledger, hints=hints, names=names)
        assert row not in opening and "红钻 1" not in opening
        assert next_ep.snapshot.count(row) == next_ep.snapshot.count("红钻 1") == 1


class Bag:
    """假装备栏:executor 每次 read 都返回当前的物品;device 的拖动和点击改变它。"""

    def __init__(self, names):
        self.names, self.confirm = list(names), None

    def read(self, image):
        return [Item(n, *cell_center(n), str(n), name) for n, name in enumerate(self.names, start=1)]

    def identify(self, cell):                         # 确认框里的图标:空白画面上认不出
        return None, 0.0, None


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
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image, *_: (0.948, 0.301) if bag.confirm else None)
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
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image, *_: (0.948, 0.301) if pending["merge"] else None)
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
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image, *_: (0.948, 0.301) if bag.confirm else None)
    ex = PrepareExecutor(dev, lambda image: [], raw=lambda a, b: "", sleep=lambda s: None, equipment=bag)
    ex.book = book
    return ex



def board():
    from cwagent.vision.board import Slot

    return [Slot("front", 0, 0.3885, 0.372, "阿格莱雅", 1), Slot("front", 1, 0.463, 0.372, "景元", 1)]


class TwoColumns(Dev):
    """按住装备时(shifted)每件左边冒出 50 像素宽的预览图标、左边的列被挤开 42 像素;落在预览图标上算右边那件。"""

    def __init__(self, bag, shifted=True):
        super().__init__(bag)
        self.shifted, self.pairs = shifted, []

    def drag(self, x1, y1, x2, y2, *, duration=0.4, hold=0.0):
        def at(x, y, shifted):
            for n in range(1, len(self.bag.names) + 1):
                cx, cy = cell_center(n)
                left = cx * 1920 - (42 * ((n - 1) // 6) if shifted else 0)
                if abs(y - cy) * 1080 < 35 and left - (85 if shifted else 35) <= x * 1920 <= left + 35:
                    return n
            return None

        a, b = at(x1, y1, False), at(x2, y2, self.shifted)
        self.pairs.append((a, b))
        if a and b and a != b:
            self.bag.confirm = (a, b)

    def click(self, x, y, *, button="left"):
        if x < 0.9:                                   # ✗
            self.actions.append(("cancel",))
            self.bag.confirm = None
        else:
            super().click(x, y, button=button)


EIGHT = ["轮滑鞋", "红钻", "折叠小刀", "幸运星", "生命之花", "光能电池", "量产型装甲", "和平手枪"]


def two_columns(monkeypatch, dev):
    bag = dev.bag
    ex = executor(monkeypatch, bag, dev)
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image, *_: (0.948, 0.301) if bag.confirm else None)
    monkeypatch.setattr(prep.aha_view, "read_confirm", lambda *_: [bag.names[n - 1] for n in bag.confirm] + [None])
    return ex


@pytest.mark.parametrize("shifted", [True, False])
@pytest.mark.parametrize("item,onto,pair", [(1, 7, (7, 1)), (7, 1, (7, 1)), (7, 8, (7, 8)), (2, 1, (2, 1))])
def test_compose_with_second_column(monkeypatch, shifted, item, onto, pair):
    """维护者 2026-12-29:按住装备后第二列往左挪,照原位置放会落到右列同一行那件上。跨列从左列拖起,同在左列时落点往左。"""
    dev = TwoColumns(Bag(EIGHT), shifted)
    ex = two_columns(monkeypatch, dev)
    out = ex.run([Action(type="compose", item=item, onto=onto)], [], None)
    assert dev.pairs == [pair] and "合成了" in out.results[0] and len(dev.bag.names) == 7


def test_wrong_recipe_is_cancelled_and_retried_reversed(monkeypatch):
    """确认框里不是要合成的两件:点 ✗,反过来再拖一次;还是不对就不合成(合成不可逆)。"""
    dev = TwoColumns(Bag(EIGHT))
    ex = two_columns(monkeypatch, dev)
    real = dev.drag

    def miss_once(*args, **kw):
        real(*args, **kw)
        if len(dev.pairs) == 1:
            dev.bag.confirm = (7, 2)

    dev.drag = miss_once
    out = ex.run([Action(type="compose", item=1, onto=7)], [], None)
    assert dev.pairs == [(7, 1), (1, 7)] and ("cancel",) in dev.actions and "合成了" in out.results[0]

    dev = TwoColumns(Bag(EIGHT))
    ex = two_columns(monkeypatch, dev)
    real_drag = dev.drag

    def always_wrong(*args, **kw):
        real_drag(*args, **kw)
        dev.bag.confirm = (7, 2)

    dev.drag = always_wrong
    out = ex.run([Action(type="compose", item=1, onto=7)], [], None)
    assert "不是要合成的两件,已取消" in out.results[0] and out.observe
    assert dev.bag.names == EIGHT and dev.bag.confirm is None


def test_equip_same_number_twice(monkeypatch):
    """2026-12-07 那局给同一个角色连装两件都写 1 号:第二次按眼前的装备栏算,不再报「已经用掉了」。"""
    bag = Bag(["轮滑鞋", "红钻"])
    ex = executor(monkeypatch, bag, Dev(bag))
    out = ex.run([Action(type="equip", item=1, zone="front", index=1),
                  Action(type="equip", item=1, zone="front", index=2)], [], board())
    assert out.results == ["装备 1号 → 前台1号:轮滑鞋 给了 阿格莱雅", "装备 1号 → 前台2号:红钻 给了 景元"]


class _BarChange:
    """点击或拖动后切换到回执画面。"""

    def __init__(self, before, after):
        self.image, self.after = before, after

    def grab(self):
        return Frame(self.image, 0)

    def drag(self, *args, **kwargs):
        self.image = self.after

    def click(self, x, y):
        self.image = self.after


def test_bar_shift_alone_does_not_confirm_equip(templates, monkeypatch):
    """模拟拖动没生效,回执中装备栏下移。原来唯一的一件还在,不能记成穿戴成功。"""
    monkeypatch.setattr(prep, "find_compose_confirm", lambda _: None)
    before, after = screen(1), screen(1, top=271)
    device = _BarChange(before, after)
    reader = EquipmentReader(*templates)
    ex = PrepareExecutor(device, lambda image: [TRACKING] if image is after else [], raw=lambda *_: "",
                         sleep=lambda _: None, equipment=reader)
    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], board())
    assert device.image is after
    assert out.equipped == [] and out.observe
    assert "装备栏没有变化" in out.results[-1]


def test_equip_last_item_from_shifted_bar(templates, monkeypatch):
    """没读到追踪文字也应从实际格子拖起,最后一件确实消失时仍能确认穿戴。"""
    monkeypatch.setattr(prep, "find_compose_confirm", lambda _: None)
    device = _BarChange(screen(1, top=271), screen())
    ex = PrepareExecutor(device, lambda _: [], raw=lambda *_: "", sleep=lambda _: None,
                         equipment=EquipmentReader(*templates))
    out = ex.run([Action(type="equip", text="轮滑鞋", zone="front", index=1)], [], board())
    assert round(out.marks[0]["y"] * 1080) == 271
    assert out.equipped == [("阿格莱雅", "轮滑鞋")]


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


# 特权边框(assets/borders/privilege-board.svg,44 视口):右下角蓝色实心角块上一个白色 V 和四角星
PRIVILEGE_CORNER = [(30.5156, 39.0312), (30.5156, 30.5166), (39.0303, 30.5166), (42.5, 27.0469), (44, 27.0469),
                    (44, 44), (27.0469, 44), (27.0469, 42.5)]
PRIVILEGE_V = [(30.9053, 30.2451), (35.0544, 39.1594), (39.3274, 30.2451), (41.833, 30.2451), (36.356, 41.7632),
               (33.7529, 41.7632), (28.2773, 30.2451)]


def paint_corner(img: Image.Image, index: int, fill=(0x32, 0x2D, 0xFD), glyph=(250, 250, 255)) -> None:
    """在装备栏第 index 格右下角按特权边框 svg 画角块和 V(fill、glyph 换颜色可以做反例)。"""
    from PIL import ImageDraw

    x, y = cell_center(index)
    left, top = round(x * 1920) - 35, round(y * 1080) - 35
    k = 70 / 44
    draw = ImageDraw.Draw(img)
    draw.polygon([(left + a * k, top + b * k) for a, b in PRIVILEGE_CORNER], fill=fill)
    draw.polygon([(left + a * k, top + b * k) for a, b in PRIVILEGE_V], fill=glyph)


def test_privilege_v_mark(templates):
    """特权:进阶装备右下角是蓝色角块加白色 V。白 V 画在金色角上(进阶装备普通的金框)、或者画在简易装备上都不算
    (简易装备不会变特权,维护者 2026-12-11)。"""
    d, names = templates
    r = EquipmentReader(d, names, {"1": "简易装备", "3": "进阶装备", "4": "特权装备"})
    img = screen(1, 3, 3)
    paint_corner(img, 1)
    paint_corner(img, 2)
    paint_corner(img, 3, fill=(225, 191, 101))
    items = r.read(img)
    assert [(i.name, i.privileged) for i in items] == [("轮滑鞋", False), ("反重力皮靴", True), ("反重力皮靴", False)]
    assert not any(i.scripted or i.aha for i in items)


def test_privilege_return_uses_tracking_on_new_prepare_frame(tmp_path, templates, monkeypatch):
    """之前没读到追踪提示,特权面板关闭后的备战图已读到,回栏核对不能沿用默认高度。"""
    from .test_privilege_card import CONFIRM, PANEL, PREPARE

    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    panel = screen(1)
    options = tb([(t.replace("战场进化手册", "反重力皮靴"), x, y) for t, x, y in PANEL])
    bag = screen(1, 3)
    paint_corner(bag, 2)
    returned = screen()
    returned.paste(bag, (0, 23))
    reader = EquipmentReader(*templates, categories={"3": "进阶装备"})
    control = EquipmentReader(*templates, categories={"3": "进阶装备"})
    control.top = grid_top([TRACKING])
    assert control.read(returned)[1].privileged
    device = _BarChange(panel, returned)
    runner = Runner(device, object(), Trace(tmp_path / "run"), settle=False,
                    ocr=lambda image: options if image is panel else tb(PREPARE) + [TRACKING])
    runner.equipment_reader = reader
    runner._privilege_role = "那刻夏"
    runner.ledger.equipped = {"那刻夏": ["反重力皮靴"]}
    results = runner._privilege_actions([CONFIRM])
    assert "2号" in results[-1] and "已回到装备栏" in results[-1]
    assert "那刻夏" not in runner.ledger.equipped


def test_white_glyph_alone_is_not_privilege():
    """2026-12-11 实时画面:红烧狮子头(餐品改件,右下角白色厨师帽)被报成「·特权」。原来只看 V 区域够不够白,
    阿哈、剧本、骇客、餐品改件的白色徽标全都满足;星航履、掩体生成枪、未唱名面具的官方图标本身也满足。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    items = r.read(real_bar("bar-script-hack-food.png"))
    assert [(i.name, i.privileged, i.scripted, i.aha, i.hacked) for i in items] == [
        ("虫洞掘进钻头", False, True, False, False), ("骇客改件", False, False, False, True),
        ("红烧狮子头", False, False, False, False)]
    assert format_items(items) == ("1号 虫洞掘进钻头(星核猎手剧本装备);2号 骇客改件(拖给银狼LV.999才生效);"
                                   "3号 红烧狮子头(餐品改件)")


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


def test_open_and_take_default_zone_to_bench():
    """道具只在备战席,open/take 省略 zone 时默认 bench,不影响原有校验和执行。"""
    o = Action(type="open", index=1)
    t = Action(type="take", index=2, text="轮滑鞋")
    assert o.zone == "bench" and t.zone == "bench"
    with pytest.raises(ValueError, match="take 操作缺少 text"):
        Action(type="take", index=2)
    with pytest.raises(ValueError, match="zone 填 aha 只用于 equip"):
        Action(type="take", zone="aha", index=2, text="轮滑鞋")

    game = BoxGame()
    from cwagent.vision.board import Slot

    ex = PrepareExecutor(game, game.ocr, raw=lambda a, b: "", sleep=lambda s: None)
    board = [Slot("bench", 0, 0.2285, 0.845, "道具(可开启)", None, 0.66)]
    out = ex.run([Action(type="open", index=1), Action(type="take", index=1, text="幸运星")], [], board)
    assert out.results[0].endswith("简易武装箱,可选 以太钻头、折叠小刀、量产型装甲、幸运星(没选,道具留着)")
    assert out.results[1].endswith("拿到 幸运星(来自简易武装箱)") and out.taken == [1] and game.taken == "幸运星"


HIRE = [("5费聘用书", 0.533, 0.055), ("请选择1个", 0.533, 0.090), ("黑市主理人", 0.316, 0.259), ("该状态下不可使用", 0.5, 0.276),
        ("千星商会", 0.311, 0.321), ("翡翠", 0.280, 0.354), ("克拉拉", 0.426, 0.353), ("雪衣", 0.560, 0.353),
        ("不死途", 0.706, 0.353)]   # 2026-12-21 那局 3-5 第 140 步实机读到的


class HireGame:
    """假游戏:点开聘用书后道具离开备战席,点空白关不掉,只有选一个角色才关。title 换成别的道具名也一样关不掉。"""

    def __init__(self, title="5费聘用书"):
        self.panel, self.taken, self.actions = False, None, []
        self.page = [(title, *HIRE[0][1:])] + HIRE[1:]

    def grab(self):
        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    def click(self, x, y, *, button="left"):
        self.actions.append((round(x, 3), round(y, 3)))
        if not self.panel and not self.taken and abs(x - 0.2285) < 0.01 and y > 0.8:
            self.panel = True
        elif self.panel and 0.2 < y < 0.37:
            self.taken = min(HIRE[5:], key=lambda p: abs(p[1] - x))[0]
            self.panel = False

    def ocr(self, image):
        return tb(self.page if self.panel else [] if self.taken else [("开启", 0.228, 0.870)])


def test_hiring_book_must_be_picked_once_opened():
    """聘用书打开后必须选一个才能关闭(维护者 2026-12-21;那局程序点开看完关不上,接着一直卡住):
    看的时候不去关,交给模型当场选;面板开着时 take 直接在面板上选,不再管备战席那一格(道具已经离开备战席)。"""
    from cwagent.vision.board import Slot

    game = HireGame()
    ex = PrepareExecutor(game, game.ocr, raw=lambda a, b: "", sleep=lambda s: None)
    board = [Slot("bench", 0, 0.2285, 0.845, "道具(可开启)", None, 0.66)]
    out = ex.run([Action(type="open", index=1), Action(type="buy", slot=1)], [], board)
    assert game.panel and out.forced == (1, "5费聘用书", ["翡翠", "克拉拉", "雪衣", "不死途"])
    assert "必须选一个才能关闭" in out.results[0] and len(out.results) == 1 and out.observe   # 后面的操作先不做
    assert out.seen == {}                                                   # 不算「还没开的道具」

    clicks = len(game.actions)
    out = ex.run([Action(type="take", index=1, text="五星角色")], [], [])
    assert "必须选一个才能关闭" in out.results[0] and game.panel and len(game.actions) == clicks   # 没有就不乱点
    out = ex.run([Action(type="take", index=1, text="雪衣")], [], [])      # 那一格已经空了也能选
    assert out.results[0].endswith("拿到 雪衣(来自5费聘用书)") and game.taken == "雪衣" and out.observe


def test_item_panel_that_will_not_close_is_handed_over():
    """不认识的道具点了空白还开着,同样当成必须当场选的面板,不接着点别的。"""
    from cwagent.vision.board import Slot

    game = HireGame(title="专家邀请函")
    ex = PrepareExecutor(game, game.ocr, raw=lambda a, b: "", sleep=lambda s: None)
    out = ex.run([Action(type="open", index=1)], [], [Slot("bench", 0, 0.2285, 0.845, "道具(可开启)", None, 0.66)])
    assert out.forced is not None and out.forced[1] == "专家邀请函" and game.panel and out.seen == {}


def test_peek_items_stops_at_a_hiring_book(tmp_path, monkeypatch):
    """备战席上有两本聘用书(2026-12-21 那局 3-5 晶矿开出两本):点开第一本关不掉时不能接着点第二本。
    原来接着点,第一本的面板还开着,就把它的选项记成了第二本的,之后程序以为第二本看过了、不再点,
    模型拿着错的选项,3-6 自己打开才发现不一样。"""
    from cwagent.vision.boxes import BENCH_X

    class Two:
        def __init__(self):
            self.panel, self.actions = False, []

        def grab(self):
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

        def click(self, x, y, *, button="left"):
            self.actions.append((round(x, 3), round(y, 3)))
            if not self.panel and abs(x - BENCH_X[2]) < 0.01 and y > 0.8:
                self.panel = True               # 第一本(3 号)打开后离开备战席,点空白关不掉

        def drag(self, *a, **k):
            pass

        def move(self, *a, **k):
            pass

    game = Two()

    def ocr(image, region=None):
        bench = [("开启", BENCH_X[3], 0.881)] + ([] if game.panel else [("开启", BENCH_X[2], 0.881)])
        return tb([("备战阶段", 0.149, 0.065), ("3-5", 0.149, 0.1), ("商店", 0.845, 0.909)] + bench
                  + (HIRE if game.panel else []))

    r = Runner(game, object(), Trace(tmp_path / "run"), ocr=ocr, settle=False, log=lambda m: None)
    monkeypatch.setattr(r, "ready_prepare", lambda **_: (game.grab(), ocr(None)))
    r._peek_items(140, ocr(None))
    assert r._forced == (3, "5费聘用书", ["翡翠", "克拉拉", "雪衣", "不死途"]) and r.ledger.items == {}
    assert not any(abs(x - BENCH_X[3]) < 0.01 for x, _ in game.actions)          # 第二本没点
    assert r._peek_items(141, ocr(None)) is None                                 # 面板开着时不再点道具


def test_open_item_panel_stops_routines_and_tells_the_model(tmp_path):
    """备战界面上开着道具面板时:固定流程、开商店都不做(原来开商店一直提示「该状态下不可使用」、当成开场动画在等),
    局面里告诉模型要当场选、怎么选。"""
    from cwagent.orchestrator.loop import forced_panel_text

    panel = tb([("备战阶段", 0.149, 0.065), ("3-5", 0.149, 0.1), ("出战", 0.947, 0.694)] + HIRE)
    text = forced_panel_text(panel, (3, "5费聘用书", []))
    assert "「5费聘用书」,可选 翡翠、克拉拉、雪衣、不死途" in text and "index 填 3" in text and "必须选一个" in text
    assert forced_panel_text(tb([("备战阶段", 0.149, 0.065)]), None) == ""

    class Dev:
        actions = []

        def grab(self):
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

        def click(self, *a, **k):
            self.actions.append(a)

    dev = Dev()
    r = Runner(dev, object(), Trace(tmp_path / "run"), ocr=lambda image, region=None: panel, settle=False, log=lambda m: None)
    r._node = "3-5"
    assert r.ready_prepare() is None and r.macros(None, panel, "3-5") is None and dev.actions == []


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
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image, *_: (0.948, 0.301) if bag.confirm else None)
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
    """特权判定按特权边框 svg 里那个白色 V 的形状做掩码:边框的渐变色不算(维护者 2026-11-16 发现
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
              "355200902": "能量星徽", "355200502": "击破星徽", "353101": "红烧狮子头", "350204": "幸运星",
              "350205": "生命之花", "35030407": "胜利之旗", "35030707": "虫洞掘进钻头", "47030102": "火力风暴潮",
              "47030106": "流星飞翼", "35030305": "掩体生成枪", "47030108": "星航履", "47030306": "未唱名面具"}
# 各模板的类别(变种按类别限定):简易装备 8 件以 3502 开头,星徽以 3551、3552 开头,其余这里都是进阶装备
REAL_CATEGORIES = {k: ("简易装备" if k.startswith("3502") else "星徽" if k.startswith(("3551", "3552"))
                       else "钻石" if k == "350602" else "餐品改件" if k == "353101" else "进阶装备") for k in REAL_NAMES}


def real_bar(name: str, *, shift: int = 0) -> Image.Image:
    img = Image.new("RGB", (1920, 1080), (0, 0, 0))
    img.paste(Image.open(REAL / name).convert("RGB"), (1720, 170 + shift))
    return img


@pytest.mark.parametrize("name,top,size,expected", [
    ("scripted-first.jpg", 268, (1920, 1080), ["武器大师", "斩首行动", "骇客改件"]),
    ("bar-aha-skates.png", 274, (1280, 720), ["生命之花", "轮滑鞋", "流星飞翼", "杀红眼", "骇客改件"]),
])
def test_tracked_bar_preserves_item_names_with_small_offsets(name, top, size, expected):
    """将实机装备栏裁图移到 issue #6 报告范围的两端。标准和略有偏差的高度都应保留原图的名称。"""
    reader = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    image = real_bar(name, shift=top - 248).resize(size)
    reader.top = grid_top([TRACKING])
    assert [i.name for i in reader.read(real_bar(name, shift=23).resize(size))] == expected
    assert [i.name for i in reader.read(image)] == expected


@pytest.mark.parametrize("name, count", [("scripted-5.jpg", 5), ("scripted-first.jpg", 3), ("emblem-1.jpg", 1),
                                         ("empty-curtain.jpg", 0), ("empty-stars.jpg", 0)])
def test_real_bar_occupancy(tmp_path, name, count):
    """有没有东西看方框,和认不认得出无关:没有模板时照样数对件数,空格(幕布、星空背景)不算。
    骇客改件按角标认,不靠模板。"""
    reader = EquipmentReader(tmp_path, {})
    for shift in (0, 23):
        items = reader.read(real_bar(name, shift=shift))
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


def test_aha_equipment_full_resolution():
    """2026-12-11 实机 2-2:商店买的阿哈轮滑鞋插在装备栏第 2 格;阿哈·简易武装箱开出的阿哈光能电池和普通光能电池
    同时在栏里(第二列也有装备)。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    items = r.read(real_bar("bar-aha-skates.png"))
    assert [(i.name, i.aha) for i in items] == [("生命之花", False), ("轮滑鞋", True), ("流星飞翼", False),
                                                ("杀红眼", False), ("骇客改件", False)]
    assert not any(i.privileged or i.scripted for i in items)
    items = r.read(real_bar("bar-aha-battery-two-columns.png"))
    assert [(i.name, i.aha) for i in items] == [("光能电池", False), ("生命之花", False), ("光能电池", True),
                                                ("武器大师", False), ("胜利之旗", False), ("流星飞翼", False),
                                                ("杀红眼", False), ("骇客改件", False)]
    assert [round(i.x, 3) for i in items[-2:]] == [0.919, 0.919]          # 第 7 格起是左边第二列
    assert not any(i.privileged or i.scripted for i in items)


@pytest.mark.parametrize("key", ["35030305", "47030108", "47030306"])
def test_icons_with_white_corner_need_blue_privilege_block(key):
    """掩体生成枪、星航履、未唱名面具的官方图标右下角本来就够白,原来不套特权框也报「·特权」(2026-11-19、
    11-21、12-06、12-07 几局)。现在要蓝色角块上的 V 才算。"""
    from PIL import ImageDraw

    r = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    img = Image.new("RGB", (1920, 1080), (60, 20, 40))
    for index in (1, 2):
        x, y = cell_center(index)
        cx, cy = round(x * 1920), round(y * 1080)
        ImageDraw.Draw(img).rectangle((cx - 35, cy - 35, cx + 34, cy + 34), outline=(225, 191, 101), width=2)
        icon = Image.open(REAL / "templates" / f"{key}.png").convert("RGBA").resize((66, 66))
        img.paste(icon, (cx - 33, cy - 33), icon)
    paint_corner(img, 2)
    items = r.read(img)
    assert [(i.name, i.privileged) for i in items] == [(REAL_NAMES[key], False), (REAL_NAMES[key], True)]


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


# ---------------------------------------------------------------- 星核猎手剧本装备名单
def script_panel_image() -> Image.Image:
    """星核猎手羁绊详情顶部 3 个剧本装备图标的实机截取(2026-12-11 2-2,像素 240~500、215~305)。"""
    img = Image.new("RGB", (1920, 1080), (20, 20, 30))
    img.paste(Image.open(REAL / "script-panel.png").convert("RGB"), (240, 215))
    return img


def test_script_panel_icons():
    """详情里只有图标没有名字:用装备模板认(点开第 1 个图标弹出的装备卡写着虫洞掘进钻头,和模板一致)。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    assert r.read_script_panel(script_panel_image()) == ["虫洞掘进钻头", "武器大师", "斩首行动"]


def test_script_items_marked_by_name():
    """与揭示装备同名的都是剧本装备(羁绊备注);自己合成的同名装备角标是黄色、和发放的淡紫角标不同,
    所以按名单标。阿哈装备不算。"""
    r = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    r.script_names = {"杀红眼", "轮滑鞋"}
    items = r.read(real_bar("bar-aha-skates.png"))
    assert [(i.name, i.scripted, i.aha) for i in items] == [
        ("生命之花", False, False), ("轮滑鞋", False, True), ("流星飞翼", False, False), ("杀红眼", True, False),
        ("骇客改件", False, False)]


def test_runner_reads_script_list_from_hunter_detail(tmp_path, monkeypatch):
    """星核猎手出现在左侧羁绊里:程序点开羁绊详情读 3 件剧本装备、点空白关掉,名单记进整局事实,只读一次。"""
    from cwagent.capture import Frame
    from cwagent.orchestrator import loop
    from cwagent.orchestrator.loop import Runner, Trace
    from cwagent.vision.annotate import BOND_ICON_X
    from cwagent.vision.boxes import CLOSE_POINT

    prep = [TextBox("备战阶段", 0.149, 0.065, 0.05, 0.03, 0.95), TextBox("星核猎手", 0.079, 0.386, 0.05, 0.03, 0.95),
            TextBox("2/3/5/7", 0.080, 0.418, 0.04, 0.03, 0.95)]
    detail = prep + [TextBox("星核猎手", 0.199, 0.146, 0.05, 0.03, 0.95),
                     TextBox("剧本装备，并随羁绊等级解锁并发放。", 0.24, 0.336, 0.2, 0.03, 0.95)]

    class Device:
        def __init__(self):
            self.clicks, self.open = [], False

        def click(self, x, y):
            self.clicks.append((round(x, 3), round(y, 3)))
            self.open = (x, y) != CLOSE_POINT

        def grab(self):
            return Frame(image=script_panel_image() if self.open else Image.new("RGB", (1920, 1080)), timestamp=0.0)

    class Brain:
        system = ""

    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    device = Device()
    r = Runner(device, Brain(), Trace(tmp_path / "run"), ocr=lambda _image: detail if device.open else prep,
               log=lambda _: None)
    r.equipment_reader = EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)
    r.ready_prepare = lambda **_: (device.grab(), prep)
    assert r._read_scripts(1, prep) is not None
    assert device.clicks == [(BOND_ICON_X, round(0.386 + 0.016, 3)), CLOSE_POINT]
    assert r.equipment_reader.script_names == {"虫洞掘进钻头", "武器大师", "斩首行动"}
    assert any(f.startswith("星核猎手本局揭示的剧本装备:虫洞掘进钻头、武器大师、斩首行动") for f in r.ledger.facts)
    assert r._read_scripts(2, prep) is None and len(device.clicks) == 2       # 读到了就不再点
    r.equipment_reader.script_names, r._script_tries = set(), 0
    assert r._read_scripts(3, [prep[0]]) is None and len(device.clicks) == 2   # 列表里没有星核猎手:不点


def test_equipping_a_privileged_item_keeps_the_suffix(monkeypatch):
    """2026-12-18 那局:高周波电锯·特权装给大黑塔,回执和本局档案只记成「高周波电锯」。"""
    from dataclasses import replace

    class PrivilegedBag(Bag):
        def read(self, image):
            return [replace(i, privileged=True) for i in super().read(image)]

    bag = PrivilegedBag(["高周波电锯"])
    dev = Dev(bag)
    monkeypatch.setattr(prep, "find_compose_confirm", lambda image, *_: None)
    ex = PrepareExecutor(dev, lambda image: [], raw=lambda a, b: "", sleep=lambda s: None, equipment=bag)
    from cwagent.vision.board import Slot

    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], [Slot("front", 0, 0.3885, 0.372, "大黑塔", 2)])
    assert out.results == ["装备 1号 → 前台1号:高周波电锯·特权 给了 大黑塔"]
    assert out.equipped == [("大黑塔", "高周波电锯·特权")]


def test_gold_trash_bag_from_extra_templates(db):
    """2026-12-18 那局 2-7 首领掉的金垃圾袋:官方装备数据里没有,原来报「认不出」,不能按名字 equip。
    装备补充(knowledge/equipment.yaml)加上名字,模板是实机截图裁的格子;右下角的蓝底白 V 不算特权。"""
    from cwagent.knowledge.equipment import EquipmentBook, load_extra

    extra = {e["name"]: e for e in load_extra()}
    assert extra["金垃圾袋"]["category"] == "其他"
    book = EquipmentBook(db)
    assert "金垃圾袋" in book.by_name and book.category("金垃圾袋") == "其他"
    assert "金垃圾袋" not in EquipmentBook(db, extra=[]).by_name
    r = EquipmentReader(REAL / "templates", {**REAL_NAMES, "x-gold-trash-bag": "金垃圾袋"},
                        {**REAL_CATEGORIES, "x-gold-trash-bag": "其他"})
    items = r.read(real_bar("bar-gold-trash-bag.png"))
    assert len(items) == 5 and items[0].name == "光能电池"
    assert (items[3].name, items[3].privileged) == ("金垃圾袋", False)


def test_extra_equipment_goes_into_the_knowledge_base():
    from cwagent.knowledge.build import build
    from tests.fixtures.official_sample import config

    k = build(config(), [], extra_equipment=[{"id": "x-gold-trash-bag", "name": "金垃圾袋", "category": "其他",
                                             "properties": [{"name": "前台强度", "value": "30%"}]}])
    entry = next(e for e in k.entries["equipment"] if e.name == "金垃圾袋")
    assert entry.id == "x-gold-trash-bag" and entry.data["properties"] == [{"name": "前台强度", "value": "30%"}]

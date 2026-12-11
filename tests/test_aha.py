"""欢愉的阿哈:面板定位、详情卡、合成确认框(2026-12-11 实机 2-2 截图裁出的样本),交给阿哈的执行流程和拦截。"""

import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from cwagent.brain.screen_agent import Action
from cwagent.capture import Frame
from cwagent.knowledge.equipment import EquipmentBook
from cwagent.orchestrator.prepare import PrepareExecutor, _remap_drag
from cwagent.vision.annotate import AHA_PANEL
from cwagent.vision import aha
from cwagent.vision.boxes import CLOSE_POINT
from cwagent.vision.equipment import EquipmentReader, Item, cell_center, find_compose_confirm
from cwagent.vision.ocr import TextBox
from cwagent.vision.shop import aha_card, format_shop

from .test_equipment import REAL, REAL_CATEGORIES, REAL_NAMES

AHA = Path(__file__).parent / "fixtures" / "aha"
PANELS_AT = (288, 130)          # 面板合集样本在 1920x1080 里的左上角(aha.PANEL_AREA)
CARD_AT = (795, 520)            # 详情卡装备格样本
CONFIRM_AT = (250, 250)         # 阿哈合成确认框样本:✓ 在 (494, 381)
OK = (494 / 1920, 381 / 1080)
# 详情卡打开时的文字:标题「阿哈」、「推荐」,「可合成」标在下一件阿哈装备要合成的那一格上方
CARD_BOXES = [TextBox("阿哈", 0.38, 0.085, 0.03, 0.03, 0.95), TextBox("推荐", 0.62, 0.30, 0.03, 0.03, 0.95)]


def can_compose(x: int) -> TextBox:
    return TextBox("可合成", x / 1920, 0.47, 0.03, 0.02, 0.95)


def screen(*layers: tuple[str, tuple[int, int]]) -> Image.Image:
    img = Image.new("RGB", (1920, 1080), (40, 30, 90))
    for name, at in layers:
        img.paste(Image.open(AHA / name).convert("RGB"), at)
    return img


def reader() -> EquipmentReader:
    return EquipmentReader(REAL / "templates", REAL_NAMES, REAL_CATEGORIES)


# ---------------------------------------------------------------- 识别
@pytest.mark.parametrize("fixture, y", [("panels-aha-only.png", 0.282), ("panels-4.png", 0.313)])
def test_aha_panel_found_among_panels(fixture, y):
    """商店收起时面板合集最多 4 块、顺序不固定(2026-12-04 实测):在整个合集里按深红横条找阿哈面板。"""
    x, cy, w, h = aha.aha_panel(screen((fixture, PANELS_AT)), False)
    assert abs(x - 0.24) < 0.01 and abs(cy - y) < 0.01 and 0.13 < w < 0.17 and 0.04 < h < 0.07
    assert all(type(v) is float for v in (x, cy, w, h))


def test_no_aha_panel():
    """没激活欢愉(这张是奇兽花园面板)不报阿哈面板;商店展开时只看展开位置。"""
    assert aha.aha_panel(screen(("panels-no-aha.png", PANELS_AT)), False) is None
    assert aha.aha_panel(screen(("panels-aha-only.png", PANELS_AT)), True) is None
    x, y, _, _ = aha.aha_panel(screen(("panel-shop-open.png", (420, 350))), True)
    assert abs(x - 0.2975) < 0.005 and abs(y - 0.3705) < 0.005


def test_read_aha_card():
    """详情卡底部 3 格:折叠小刀、轮滑鞋(阿哈装备),第 3 格锁着;「可合成」标在第 1 格上方。"""
    image = screen(("card-knife-skates-lock.png", CARD_AT))
    card = aha.read_card(image, CARD_BOXES + [can_compose(848)], reader())
    assert [(s.name, s.locked, s.next) for s in card.slots] == [("折叠小刀", False, True), ("轮滑鞋", False, False),
                                                               (None, True, False)]
    assert aha.describe(card) == "1 折叠小刀 ← 下一件阿哈装备和它合成;2 轮滑鞋;3 锁着"
    assert aha.read_card(image, [], reader()) is None              # 卡没打开


def test_aha_card_after_compose():
    """合成后第 1 格变成火力风暴潮,「可合成」移到第 2 格。没读到标签时按第一件没锁的简易装备算。"""
    image = screen(("card-firestorm-skates-lock.png", CARD_AT))
    card = aha.read_card(image, CARD_BOXES + [can_compose(935)], reader())
    assert aha.describe(card) == "1 火力风暴潮;2 轮滑鞋 ← 下一件阿哈装备和它合成;3 锁着"

    class Book:
        def category(self, name):
            return {"火力风暴潮": "进阶装备", "轮滑鞋": "简易装备"}.get(name, "")

    card = aha.read_card(image, CARD_BOXES, reader())
    assert card.target() is None and card.target(Book()).name == "轮滑鞋"


def test_aha_confirm_box():
    """确认框贴在阿哈面板旁边:原来只在右侧找 ✓,找不到;按阿哈的范围找到后读出「轮滑鞋 + 折叠小刀 = 火力风暴潮」。"""
    image = screen(("panels-aha-only.png", PANELS_AT), ("confirm-skates-knife-firestorm.png", CONFIRM_AT))
    assert find_compose_confirm(image) is None
    ok = find_compose_confirm(image, aha.CONFIRM_AREA)
    assert abs(ok[0] - OK[0]) < 0.003 and abs(ok[1] - OK[1]) < 0.003
    assert aha.read_confirm(image, ok, reader()) == ["轮滑鞋", "折叠小刀", "火力风暴潮"]


# ---------------------------------------------------------------- 执行
class AhaDev:
    """装备栏 + 左上只有阿哈一块面板。阿哈装备拖到面板上弹出确认框,点 ✓ 后从装备栏消失、阿哈第 1 格变成成品;
    普通装备拖上去没反应;拖到别处当作给了角色。点面板打开详情卡,点空白处关掉。"""

    def __init__(self, bag: list[tuple[str, bool]]):
        self.real = reader()                     # 详情卡、确认框里的图标用真的装备模板认
        self.bag, self.pending, self.composed, self.card = list(bag), None, False, False
        self.actions: list[tuple] = []
        self.panel = aha.aha_panel(screen(("panels-aha-only.png", PANELS_AT)), False)

    def read(self, image):                       # 当作装备识别用:装备栏按 bag 给
        return [Item(n, *cell_center(n), str(n), name, aha=a) for n, (name, a) in enumerate(self.bag, start=1)]

    def __getattr__(self, name):
        return getattr(self.real, name)

    def ocr(self, image):
        return CARD_BOXES + [can_compose(935 if self.composed else 848)] if self.card else []

    def grab(self):
        layers = [("panels-aha-only.png", PANELS_AT)]
        if self.pending:
            layers.append(("confirm-skates-knife-firestorm.png", CONFIRM_AT))
        if self.card:
            layers.append(("card-firestorm-skates-lock.png" if self.composed else "card-knife-skates-lock.png", CARD_AT))
        return Frame(image=screen(*layers), timestamp=0)

    def near(self, x, y, at) -> bool:
        return abs(x - at[0]) < 0.01 and abs(y - at[1]) < 0.01

    def drag(self, x1, y1, x2, y2, *, duration=0.4, hold=0.0):
        self.actions.append(("drag", round(x2, 3), round(y2, 3)))
        idx = {cell_center(n): n for n in range(1, len(self.bag) + 1)}
        n = idx.get((x1, y1))
        if n and self.near(x2, y2, self.panel):
            if self.bag[n - 1][1]:
                self.pending = n
        elif n:                                  # 拖给角色
            self.bag.pop(n - 1)

    def click(self, x, y, *, button="left"):
        self.actions.append(("click", round(x, 3), round(y, 3)))
        if self.pending:
            if self.near(x, y, OK):
                self.bag.pop(self.pending - 1)
                self.composed = True
            self.pending = None
        elif self.near(x, y, self.panel):
            self.card = True
        elif (x, y) == CLOSE_POINT:
            self.card = False


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "k.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE equipment (id TEXT, name TEXT, summary TEXT)")
    con.execute("CREATE TABLE recipes (product_id TEXT, a_id TEXT, b_id TEXT, craft_id TEXT)")
    con.execute("CREATE TABLE guides (data TEXT)")
    for i, n, c in (("1", "轮滑鞋", "简易装备"), ("2", "折叠小刀", "简易装备"), ("3", "火力风暴潮", "进阶装备"),
                    ("4", "光能电池", "简易装备"), ("5", "反重力皮靴", "进阶装备")):
        con.execute("INSERT INTO equipment VALUES (?, ?, ?)", (i, n, json.dumps({"category": c})))
    con.execute("INSERT INTO recipes VALUES ('3', '1', '2', NULL)")
    con.execute("INSERT INTO recipes VALUES ('5', '1', '1', NULL)")
    con.commit()
    con.close()
    return EquipmentBook(path)


def executor(dev: AhaDev, book=None) -> PrepareExecutor:
    ex = PrepareExecutor(dev, dev.ocr, raw=lambda a, b: "", sleep=lambda s: None, equipment=dev)
    ex.book = book
    return ex


def test_equip_aha_updates_card_from_confirm(book):
    """按名字把阿哈轮滑鞋交给阿哈:栏里同名的普通版不动;拖到面板、点 ✓,报出合成结果。阿哈的装备整局固定,
    按确认框更新(合成的那格换成成品,「可合成」移到下一件简易装备),不再点开详情卡。"""
    dev = AhaDev([("轮滑鞋", False), ("轮滑鞋", True), ("红钻", False)])
    ex = executor(dev, book)
    ex.aha = aha.read_card(screen(("card-knife-skates-lock.png", CARD_AT)), CARD_BOXES + [can_compose(848)], reader())
    out = ex.run([Action(type="equip", text="轮滑鞋", zone="aha")], [], None)
    assert dev.actions == [("drag", round(dev.panel[0], 3), round(dev.panel[1], 3)), ("click", 0.257, 0.353)]
    assert dev.bag == [("轮滑鞋", False), ("红钻", False)]
    assert out.results == ["装备「轮滑鞋」→ 阿哈:轮滑鞋 交给了阿哈,和阿哈身上的 折叠小刀 合成了 火力风暴潮;"
                           "阿哈的装备:1 火力风暴潮;2 轮滑鞋 ← 下一件阿哈装备和它合成;3 锁着;"
                           "装备栏现在是 1号 轮滑鞋;2号 红钻"]
    assert not out.observe and out.equipped == []
    assert [s.next for s in ex.aha.slots] == [False, True, False]


def test_equip_aha_reads_card_when_unknown(book):
    """还没读过阿哈详情卡时,合成后点开读一次再关掉。"""
    dev = AhaDev([("轮滑鞋", True)])
    ex = executor(dev, book)
    out = ex.run([Action(type="equip", item=1, zone="aha")], [], None)
    assert [a[0] for a in dev.actions] == ["drag", "click", "click", "click"] and not dev.card
    assert "阿哈的装备:1 火力风暴潮;2 轮滑鞋 ← 下一件阿哈装备和它合成;3 锁着" in out.results[0]


def test_drag_onto_aha_panel_marks_card_stale(book):
    """阿哈小道具(拆装扳手、冶金炉、特权赋予卡)拖到阿哈面板上会改阿哈的装备:标记重读;拖到别处不标。"""
    dev = AhaDev([])
    ex = executor(dev, book)
    ex.run([Action(type="drag", x=0.9, y=0.15, x2=0.4, y2=0.45)], [], None)
    assert not ex.aha_stale
    ex.run([Action(type="drag", x=0.9, y=0.15, x2=dev.panel[0], y2=dev.panel[1])], [], None)
    assert ex.aha_stale


def test_aha_gear_only_goes_to_aha(book):
    """阿哈装备不能给角色、不能在装备栏里合成;按名字给角色时挑普通版。"""
    from cwagent.vision.board import Slot

    board = [Slot("front", 0, 0.3885, 0.372, "阿格莱雅", 1)]
    dev = AhaDev([("轮滑鞋", True), ("轮滑鞋", False), ("轮滑鞋", True)])
    ex = executor(dev, book)
    out = ex.run([Action(type="equip", item=1, zone="front", index=1)], [], board)
    assert "轮滑鞋是阿哈装备,只能交给阿哈(equip 的 zone 写 aha),不能给角色" in out.results[0] and out.observe
    out = ex.run([Action(type="compose", item=1, onto=3)], [], board)
    assert "阿哈装备不能在装备栏里合成,只能交给阿哈" in out.results[0] and out.observe
    out = ex.run([Action(type="compose", text="反重力皮靴")], [], board)    # 按成品名找材料:不拿阿哈装备凑
    assert "凑不齐「反重力皮靴」的材料" in out.results[0]
    assert dev.actions == []
    out = ex.run([Action(type="equip", text="轮滑鞋", zone="front", index=1)], [], board)
    assert out.results == ["装备「轮滑鞋」→ 前台1号:轮滑鞋 给了 阿格莱雅"]
    assert [a for _, a in dev.bag] == [True, True]


def test_plain_gear_refused_by_aha(book):
    """普通装备拖到面板上没反应:装备栏不变,报原因。"""
    dev = AhaDev([("光能电池", False)])
    out = executor(dev, book).run([Action(type="equip", item=1, zone="aha")], [], None)
    assert "装备栏没有变化,阿哈没有收下" in out.results[0] and out.observe and dev.bag == [("光能电池", False)]


def test_drag_to_aha_panel_remapped_by_real_position():
    """模型在商店展开时把阿哈小道具拖到阿哈面板:收起后按画面上找到的面板换算(4 块面板时阿哈不在第一块的位置)。"""
    ox0, oy0, ox1, oy1 = AHA_PANEL[True]
    a = Action(type="drag", x=0.881, y=0.152, x2=(ox0 + ox1) / 2, y2=(oy0 + oy1) / 2)
    panel = aha.aha_panel(screen(("panels-4.png", PANELS_AT)), False)
    moved = _remap_drag(a, None, panel)
    assert (moved.x, moved.y) == (0.881, 0.152)
    assert abs(moved.x2 - panel[0]) < 0.002 and abs(moved.y2 - panel[1]) < 0.002


def test_action_zone_aha():
    """zone 填 aha 只用于 equip,不用 index。"""
    assert Action(type="equip", text="轮滑鞋", zone="aha").zone == "aha"
    assert Action(type="equip", item=2, zone="aha").item == 2
    with pytest.raises(ValueError, match="缺少 item"):
        Action(type="equip", zone="aha")
    with pytest.raises(ValueError, match="只用于 equip"):
        Action(type="sell", zone="aha", index=1)
    with pytest.raises(ValueError, match="缺少 index"):
        Action(type="equip", text="轮滑鞋", zone="front")


# ---------------------------------------------------------------- 商店和装备栏的提示
def test_shop_marks_aha_cards():
    """商店里的装备都是阿哈装备(只有激活欢愉才有),「阿哈·」开头的是阿哈小道具;阿哈装备不按二星价格判断。"""
    gear = {"轮滑鞋", "光能电池"}
    assert aha_card("轮滑鞋", gear) == "阿哈装备" and aha_card("阿哈·简易武装箱", gear) == "阿哈小道具"
    assert aha_card("阿哈•简易武装箱") == "阿哈小道具" and aha_card("银狼LV.999", gear) == "" and aha_card(None) == ""
    cards = [(1, "银狼LV.999", 3), (4, "阿哈·简易武装箱", 4), (5, "轮滑鞋", 4)]
    assert format_shop(cards, {"银狼LV.999": {1}}, None, gear) == (
        "1号 银狼LV.999 2星(3 金币);4号 阿哈·简易武装箱[阿哈小道具](4 金币);5号 轮滑鞋[阿哈装备,只能交给阿哈](4 金币)")


def test_bag_combos_skip_aha_gear(book):
    """装备栏的合成提示不列阿哈装备,阿哈的箱子也不算进「缺的那一件在道具里」。"""
    items = [Item(1, 0, 0, "1", "轮滑鞋"), Item(2, 0, 0, "1", "轮滑鞋", aha=True), Item(3, 0, 0, "2", "折叠小刀")]
    assert book.combos(items) == [(1, 3, "火力风暴潮")]
    boxes = {2: ("阿哈·简易武装箱", ["轮滑鞋"]), 3: ("简易武装箱", ["折叠小刀"])}
    advice = book.with_boxes(items, boxes)
    assert advice and all("阿哈" not in line for line in advice)


def test_runner_reads_aha_card_once(tmp_path, monkeypatch, book):
    """阿哈的装备整局固定:有阿哈面板时点开详情卡读一次、关掉,之后不再点;观察里写出阿哈的装备,以及装备栏、
    商店里每件阿哈装备交给阿哈会和哪一格合成出什么。道具拖到面板、选了投资策略(aha_stale)、欢愉升到没到过的档
    (开新格子)时再读;降档再升回来不读。没有阿哈面板时不点、不写。"""
    from cwagent.orchestrator import loop
    from cwagent.orchestrator.loop import Runner, Trace

    class Brain:
        system = ""

    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    dev = AhaDev([("轮滑鞋", True), ("光能电池", False)])
    r = Runner(dev, Brain(), Trace(tmp_path / "run"), ocr=dev.ocr, log=lambda _: None)
    r.equipment, r.equipment_reader = book, dev
    r.prepare.equipment, r.prepare.book = dev, book
    r.ready_prepare = lambda **_: (dev.grab(), [])
    tier = {"v": 5}
    r._joy_tier = lambda: tier["v"]
    frame = dev.grab()
    reads = lambda: sum(1 for a in dev.actions if a[0] == "click") // 2       # 每读一次:点面板 + 点空白关掉

    r._node = "2-2"
    assert r._read_aha(1, frame, []) is not None and reads() == 1
    assert dev.actions[-1][1:] == CLOSE_POINT and not dev.card
    for node in ("2-2", "2-3", "2-4"):                                          # 之后的节点都不再点
        r._node = node
        assert r._read_aha(2, frame, []) is None
    assert reads() == 1
    text = r._aha_lines(frame.image, False, dev.read(None), [(1, "银狼LV.999", 3), (5, "轮滑鞋", 4)])
    assert text == ("阿哈的装备(点左上阿哈面板读到的详情卡,从左到右):"
                    "1 折叠小刀 ← 下一件阿哈装备和它合成;2 轮滑鞋;3 锁着\n"
                    "阿哈装备交给阿哈(equip 的 zone 写 aha)会和下一格合成:"
                    "装备栏1号轮滑鞋 → 和折叠小刀合成火力风暴潮;商店第5格轮滑鞋 → 和折叠小刀合成火力风暴潮")

    r.prepare.aha_stale = True                                                  # 道具拖到了面板上 / 选了投资策略
    assert r._read_aha(3, frame, []) is not None and reads() == 2 and not r.prepare.aha_stale
    tier["v"] = 3                                                               # 降档(或棋盘少认一个人)再升回来:不读
    assert r._read_aha(4, frame, []) is None
    tier["v"] = 5
    assert r._read_aha(5, frame, []) is None and reads() == 2
    tier["v"] = 6                                                               # 升到 6 档开第 3 格:读
    assert r._read_aha(6, frame, []) is not None and reads() == 3

    none = Frame(image=screen(("panels-no-aha.png", PANELS_AT)), timestamp=0)
    r.prepare.aha_stale = True
    assert r._read_aha(7, none, []) is None and reads() == 3                     # 没有面板:不点
    assert r._aha_lines(none.image, False, dev.read(None), []) == ""


class Gear:
    """只给装备名的知识库:商店里出现的装备卡都是阿哈装备。"""
    by_name = {"轮滑鞋": "1", "折叠小刀": "2"}


def test_buy_aha_cards_not_counted_as_roles():
    """买阿哈装备进装备栏、买阿哈小道具放备战席,都不当成买到角色(不按二星算、不记升星张数)。"""
    from tests.test_roll import Shop
    from tests.test_roll import executor as shop_executor

    shop = Shop([[("火花", 1), ("轮滑鞋", 4), ("阿哈·简易武装箱", 4), None, None]], gold=20)
    ex = shop_executor(shop)
    ex.book = Gear()
    out = ex.run([Action(type="buy", slot=2), Action(type="buy", slot=3), Action(type="buy", slot=1)], shop.boxes(), [])
    assert out.results == ["买商店第 2 格(轮滑鞋):阿哈装备进了装备栏,交给阿哈用 equip 的 zone 写 aha",
                           "买商店第 3 格(阿哈·简易武装箱):阿哈小道具,放在备战席,点「开启」看选项",
                           "买商店第 1 格(火花)"]
    assert shop.gold == 11


def test_roll_does_not_stop_for_aha_cards():
    """D 牌刷出 4 金币的阿哈装备、阿哈小道具不按「4 费卡」停。"""
    from tests.test_roll import Shop
    from tests.test_roll import executor as shop_executor

    shop = Shop([[("火花", 1), None, None, None, None],
                 [("轮滑鞋", 4), ("阿哈·简易武装箱", 4), None, None, None],
                 [("那刻夏", 1), None, None, None, None]], gold=30)
    ex = shop_executor(shop)
    ex.book, ex.level = Gear(), 7
    text = ex.run([Action(type="roll", targets=[{"name": "那刻夏"}], max_refresh=5)], shop.boxes(), []).results[0]
    assert "刷新 2 次" in text and "买到 那刻夏×1" in text and "停下来" not in text


def test_joy_tier_from_field_and_emblems():
    """欢愉档位和羁绊那一行一样算:场上(前后台)同名只算一个,备战席不算,程序装上的欢愉星徽算一个人。"""
    from cwagent.orchestrator.situation import RoleFacts, reached
    from cwagent.vision.board import Slot

    facts = RoleFacts(traits_of={n: ["欢愉"] for n in ("火花", "花火", "爻光", "银狼LV.999", "砂金•戏浪")} | {"景元": []},
                      layers={"欢愉": [3, 5, 6, 8]}, emblems={"欢愉星徽": "欢愉"})
    board = [Slot("front", i, 0, 0, name=n, stars=1) for i, n in enumerate(("火花", "花火", "爻光", "爻光", "景元"))]
    board += [Slot("bench", 0, 0, 0, name="银狼LV.999", stars=1)]
    assert reached(board, facts, "欢愉") == 3
    board.append(Slot("back", 0, 0, 0, name="银狼LV.999", stars=1))
    assert reached(board, facts, "欢愉") == 3
    assert reached(board, facts, "欢愉", {"景元": ["欢愉星徽"]}) == 5
    assert reached([], facts, "欢愉") == 0

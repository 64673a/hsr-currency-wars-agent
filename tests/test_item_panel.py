"""武装箱、聘用书的选择面板(坐标取自实测;武装箱的列、聘用书的名字行、「量」漏读来自外部分叉 R5 的实机修正)。"""

from PIL import Image

from cwagent.capture import Frame
from cwagent.orchestrator.prepare import PrepareExecutor, PrepareResult
from cwagent.vision.boxes import read_panel
from cwagent.vision.ocr import TextBox


def tb(items):
    return [TextBox(t, x, y, 0.05, 0.02, 0.9) for t, x, y in items]


HEAD = [("简易武装箱", 0.535, 0.056), ("请选择1个", 0.535, 0.091)]
CARDS = [("以太钻头", 0.308, 0.309), ("折叠小刀", 0.460, 0.310), ("量产型装甲", 0.611, 0.310), ("幸运星", 0.762, 0.310)]


def names(panel):
    return [b.text for b in panel[1]]


def test_simple_armory_needs_all_four_cards_in_their_columns():
    assert names(read_panel(tb(HEAD + CARDS + [("查看详情", 0.314, 0.363)]))) == ["以太钻头", "折叠小刀", "量产型装甲", "幸运星"]
    # 弹出动画:标题出来了,卡只露出三张 → 先不给选项,等下一眼
    assert read_panel(tb(HEAD + CARDS[:3])) == ("简易武装箱", [])
    # 背后面板合集的「等级 10/18」不在选项行
    assert names(read_panel(tb(HEAD + CARDS + [("等级10/18", 0.288, 0.263)])))[0] == "以太钻头"


def test_missing_first_character_of_mass_produced_armor_is_restored():
    cards = [c if c[0] != "量产型装甲" else ("产型装甲", c[1], c[2]) for c in CARDS]
    assert "量产型装甲" in names(read_panel(tb(HEAD + cards)))


def test_hiring_book_reads_names_from_the_golden_bar():
    """5 费聘用书:卡上方三行是羁绊,名字在卡底金色条里。"""
    boxes = tb([("5费聘用书", 0.535, 0.056), ("请选择1个", 0.535, 0.091),
                ("连击", 0.31, 0.29), ("少女乐队", 0.31, 0.31), ("希露瓦", 0.31, 0.352),
                ("仙舟", 0.46, 0.29), ("景元", 0.46, 0.353), ("×1", 0.61, 0.352)])
    assert names(read_panel(boxes)) == ["希露瓦", "景元"]


def test_prompt_outside_the_panel_title_is_not_a_panel():
    assert read_panel(tb([("请选择奇美拉", 0.777, 0.504)])) is None


def test_open_waits_until_the_options_arrive():
    frames = [tb(HEAD), tb(HEAD), tb(HEAD + CARDS)]

    class Dev:
        def grab(self):
            return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

        def click(self, x, y, **k):
            pass

    seen = iter(frames + [frames[-1]] * 20)
    ex = PrepareExecutor(Dev(), lambda image, region=None: next(seen), raw=lambda a, b: "", sleep=lambda s: None)
    title, options = ex._open(PrepareResult(), 0.228, 0.80)
    assert title == "简易武装箱" and [b.text for b in options][-1] == "幸运星"

from pathlib import Path

from PIL import Image, ImageDraw
import pytest

from cwagent.capture import Frame
from cwagent.orchestrator import difficulty
from cwagent.vision.ocr import Ocr, TextBox

FIXTURES = Path(__file__).parent / "fixtures" / "difficulty"

# 假的难度列表,从低到高:A6、A7 各 9 层,A8 有 20 层(A8-1 下面紧挨着 A7-9)
LEVELS = [(6, i) for i in range(1, 10)] + [(7, i) for i in range(1, 10)] + [(8, i) for i in range(1, 21)]


class ListDevice:
    """难度列表:「返回最高职级」回到账号已解锁的最高一层(在最高时不显示);drop 每隔几下吞掉一次点击。"""

    def __init__(self, highest, start=None, drop=0):
        self.highest = LEVELS.index(highest)
        self.pos = self.highest if start is None else LEVELS.index(start)
        self.drop, self.clicks = drop, 0

    def grab(self):
        return Frame(image=Image.new("RGB", (8, 8)), timestamp=0)

    def click(self, x, y, *, button="left"):
        if abs(x - 0.726) < 0.01:
            self.pos = self.highest
            return
        self.clicks += 1
        if self.drop and self.clicks % self.drop == 0:
            return
        if (x, y) == difficulty.UP_ARROW:
            self.pos = min(self.pos + 1, len(LEVELS) - 1)
        elif (x, y) == difficulty.DOWN_ARROW:
            self.pos = max(self.pos - 1, 0)

    def ocr(self, image):
        return [] if self.pos == self.highest else [TextBox("返回最高职级", 0.726, 0.894, 0.08, 0.03, 0.9)]

    def read(self, image, boxes, ocr):
        return LEVELS[self.pos]


def run(target, highest=(8, 20), **kw):
    dev = ListDevice(highest, **kw)
    logs = []
    got = difficulty.select(dev, dev.ocr, target, logs.append, sleep=lambda s: None, read=dev.read)
    return got, LEVELS[dev.pos], logs


def test_select_layers_in_and_across_groups():
    assert run("A8-1")[:2] == ("A8-1", (8, 1))
    assert run("A8-6", start=(7, 2))[:2] == ("A8-6", (8, 6))
    assert run("A8-20", start=(8, 3))[:2] == ("A8-20", (8, 20))
    assert run("A7-3")[:2] == ("A7-3", (7, 3))
    assert run("A6-9", highest=(7, 4))[:2] == ("A6-9", (6, 9))


def test_lost_clicks_are_corrected():
    assert run("A8-1", drop=4)[:2] == ("A8-1", (8, 1))
    assert run("A6-2", drop=3)[:2] == ("A6-2", (6, 2))


def test_locked_target_uses_highest_rank():
    got, pos, logs = run("A8-1", highest=(7, 6), start=(6, 2))
    assert (got, pos) == ("A7-6", (7, 6)) and "还没解锁" in logs[-1]
    assert run("A7-8", highest=(7, 6))[:2] == ("A7-6", (7, 6))


def test_highest_rank_target():
    assert run("最高职级", highest=(8, 20), start=(8, 1))[:2] == ("A8-20", (8, 20))
    assert run("highest", highest=(7, 6))[:2] == ("A7-6", (7, 6))


def test_bad_targets_and_missing_layers():
    got, _, logs = run("A8")
    assert got is None and "看不懂" in logs[-1]
    got, _, logs = run("A7-15")          # A7 只有 9 层
    assert got is None and "没有这一层" in logs[-1]
    assert difficulty.parse_target("a8-3") == (8, 3) and difficulty.parse_target(" 最高职级 ") == difficulty.HIGHEST
    assert difficulty.parse_target("A9-1") is None and difficulty.parse_target("A8-0") is None


def test_unreadable_rank_gives_up():
    dev = ListDevice((8, 20))
    logs = []
    got = difficulty.select(dev, dev.ocr, "A8-1", logs.append, sleep=lambda s: None, read=lambda *a: None)
    assert got is None and "读不出" in logs[-1]


def test_rank_title_falls_back_to_rank_name():
    boxes = [TextBox("货币战争", 0.074, 0.047, 0.05, 0.02, 0.9), TextBox("资本帝王", 0.093, 0.296, 0.05, 0.02, 0.9)]
    assert difficulty.rank_title(boxes) == (7, 0.296)
    assert difficulty.rank_title([TextBox("A8J", 0.057, 0.297, 0.02, 0.02, 0.9)]) == (8, 0.297)
    assert difficulty.rank_title([TextBox("标准博弈", 0.082, 0.818, 0.05, 0.02, 0.9)]) is None


# ---- 实机截图(维护者账号 2026-11-14、11-30 的记录,960x540 截图只留左边一块,按原位置放回 1920x1080 的画面)

def _frame(name):
    crop = Image.open(FIXTURES / f"{name}.jpg").convert("RGB")
    canvas = Image.new("RGB", (1920, 1080))
    canvas.paste(crop.resize((crop.width * 2, crop.height * 2)), (0, int(0.15 * 1080)))
    return canvas


@pytest.fixture(scope="module")
def ocr():
    return Ocr()


@pytest.mark.parametrize("name, rank", [("a8-20", (8, 20)), ("a8-1", (8, 1)), ("a7-9", (7, 9)),
                                        ("a6-7", (6, 7)), ("a6-1", (6, 1)), ("a5-8", (5, 8))])
def test_read_rank_on_real_frames(ocr, name, rank):
    image = _frame(name)
    assert difficulty.read_rank(image, ocr(image), ocr) == rank


def test_lock_icon_left_of_layer_is_ignored(ocr):
    # 没解锁的层在数字左边多一个锁形图标(约数字一半高),只认数字
    image = _frame("a6-7")
    boxes = ocr(image)
    _, y = difficulty.find_title(image, boxes, ocr)
    ImageDraw.Draw(image).rectangle((214, int((y + 0.085) * 1080), 232, int((y + 0.115) * 1080)), fill="white")
    assert difficulty.read_rank(image, boxes, ocr) == (6, 7)


def test_runner_records_actual_difficulty(tmp_path, monkeypatch):
    # 目标没解锁、按最高职级开局时,meta.json 和整局事实记实际的难度,设置的另记一项
    import json

    from cwagent.orchestrator.loop import Runner, Trace

    monkeypatch.setattr(difficulty, "select", lambda *a, **k: "A5-6")
    r = Runner(None, None, Trace(tmp_path / "run"), ocr=object(), settle=False, difficulty="A8-1")
    record = {}
    actions = r.reflex("difficulty", None, [], record, set())
    assert actions[0].text == "开始对局" and record["note"] == "难度 A5-6"
    meta = json.loads((tmp_path / "run" / "meta.json").read_text(encoding="utf-8"))
    assert meta["difficulty"] == "A5-6" and meta["difficulty_target"] == "A8-1"
    assert r.ledger.difficulty == "A5-6"

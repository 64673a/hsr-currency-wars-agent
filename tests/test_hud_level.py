"""备战等级的整屏识别与裁图识别。用识别次数衡量开销,不依赖机器速度。"""

from types import SimpleNamespace

import pytest
from PIL import Image

from cwagent.capture import Frame
from cwagent.orchestrator.prepare import PrepareExecutor
from cwagent.vision.hud import read_hud, read_level
from cwagent.vision.ocr import Ocr, TextBox, Timed
from tests.test_ocr_cache import Counting
from tests.test_recognition_1118 import full


def test_full_screen_and_level_crop_agree_on_real_frame():
    """同一张实机截图,复用整屏框和单独裁图的读数一致,前者省一次识别。"""
    image = full("board/deployed-9-9.jpg")
    ocr = Timed(Ocr())
    boxes = ocr(image)
    assert read_level(image, ocr, boxes) == 9
    assert ocr.calls == 1 and ocr.hits == 0

    assert read_level(image, ocr) == 9
    assert ocr.calls == 2 and ocr.hits == 0
    assert read_level(image, ocr) == 9
    assert ocr.calls == 2 and ocr.hits == 1    # 只有第二次读相同裁图才命中
    assert read_level(image, ocr, ocr(image.copy())) == 9
    assert ocr.calls == 2 and ocr.hits == 2    # 命中整屏缓存后也不再查裁图


# 商店展开时不用补读生命和上场人数,纯黑图没有金币图标,只剩等级可能触发 OCR。
SHOP = TextBox("收起", 0.845, 0.909, 0.04, 0.02, 0.99)
ELSEWHERE = [TextBox("Lv.8", 0.154, 0.28, 0.04, 0.03, 0.99),
             TextBox("Lv.9", 0.50, 0.841, 0.04, 0.03, 0.99),
             TextBox("Lv.7", 0.129, 0.841, 0.04, 0.03, 0.99),
             TextBox("Lv.4", 0.154, 0.878, 0.04, 0.03, 0.99)]
CROP = TextBox("Lv.6", 0.5, 0.5, 0.4, 0.3, 0.99)


def level_box(text):
    return TextBox(text, 0.154, 0.841, 0.04, 0.03, 0.98)


@pytest.mark.parametrize(("text", "expected"), [
    ("Lv.5", 5), ("Lv5", 5), ("Lv.10", 10), (" L v . 10 ", 10), ("Lv.1 0", 10),
    ("Iv.5", 5), ("1v.5", 5), ("lv.5", 5),
])
def test_level_reuses_full_screen_box(text, expected):
    ocr = Counting()
    assert read_level(Image.new("RGB", (960, 540)), ocr, boxes=[level_box(text)]) == expected
    assert ocr.n == 0


@pytest.mark.parametrize("prefix", ["Iv.5", "1v.5"])
def test_hud_prefers_lv_over_ambiguous_prefix_for_exp(prefix):
    """区域外的框和区域内的疑似误读都在真等级前面,不能干扰经验条恢复。"""
    image = Image.new("RGB", (1920, 1080))
    exp = TextBox("12140", 0.155, 0.878, 0.03, 0.02, 0.9)
    boxes = [*ELSEWHERE, level_box(prefix), level_box("Lv.6"), exp, SHOP]
    ocr = Timed(Counting([]))

    hud = read_hud(image, boxes, ocr)
    assert (hud.level, hud.exp) == (6, "12/40")
    assert ocr.calls == 0 and ocr.hits == 0


def test_hud_falls_back_when_only_other_regions_have_levels():
    image = Image.new("RGB", (1920, 1080))
    ocr = Timed(Counting([CROP]))
    assert read_hud(image, [*ELSEWHERE, SHOP], ocr).level == 6
    assert ocr.calls == 1 and ocr.hits == 0


@pytest.mark.parametrize("text", [None, "5", "Lv.", "Lv.999", "Lv.0", "Lv.11", "Lv.05",
                                 "1v1", "1V5", "Iv5", "IV 5", "挑战1v.5", "Lv.5奖励"])
def test_level_falls_back_without_a_complete_level_box(text):
    ocr = Counting([CROP])
    boxes = [] if text is None else [level_box(text)]
    assert read_level(Image.new("RGB", (960, 540)), ocr, boxes) == 6
    assert ocr.n == 1


def test_conflicting_levels_use_crop_for_exp():
    exp = TextBox("12140", 0.155, 0.878, 0.03, 0.02, 0.9)
    boxes = [level_box("Lv.5"), level_box("Lv.7"), exp, SHOP]
    ocr = Timed(Counting([CROP]))
    hud = read_hud(Image.new("RGB", (960, 540)), boxes, ocr)
    assert (hud.level, hud.exp) == (6, "12/40")
    assert (ocr.calls, ocr.hits) == (1, 0)


@pytest.mark.parametrize("suffix", [[], [level_box("0")]])
def test_level_one_may_be_a_truncated_ten(suffix):
    """整屏把 10 的末位漏掉或拆到另一框时,按同帧裁图核对。"""
    ocr = Counting([level_box("Lv.1"), level_box("0")])
    assert read_level(Image.new("RGB", (960, 540)), ocr, [level_box("Lv.1"), *suffix]) == 10
    assert ocr.n == 1


@pytest.mark.parametrize(("text", "expected"), [
    ("Lv.1", 1), ("Lv.10", 10), ("Lv.1 0", 10), ("Lv.100", None), ("Lv.0", None), ("Lv.11", None),
])
def test_crop_reads_the_whole_level_or_nothing(text, expected):
    assert read_level(Image.new("RGB", (960, 540)), Counting([level_box(text)])) == expected


def test_level_check_after_a_new_capture_does_not_use_previous_boxes():
    """买经验时重新截图。等级区像素变化就重读,只有相同的裁图命中缓存。"""
    image = Image.new("RGB", (960, 540))
    device = SimpleNamespace(grab=lambda: Frame(image.copy(), timestamp=0))
    inner = Counting([level_box("Lv.5"), SHOP])
    ocr = Timed(inner)
    executor = PrepareExecutor(device, ocr, raw=lambda *_: "")
    boxes = executor._glance()
    assert read_hud(executor.frame.image, boxes, ocr).level == 5
    assert (ocr.calls, ocr.hits) == (1, 0)

    image.putpixel((148, 454), (255, 255, 255))
    inner.boxes = [CROP]
    assert executor._level() == 6
    image.putpixel((800, 454), (255, 255, 255))  # 等级区外
    assert executor._level() == 6
    assert (ocr.calls, ocr.hits) == (2, 1)
    image.putpixel((149, 454), (255, 255, 255))
    inner.boxes = [level_box("Lv.7")]
    assert executor._level() == 7
    assert (ocr.calls, ocr.hits) == (3, 1)

"""同样的像素再识别时直接用上次的结果。"""

from PIL import Image

from cwagent.vision.ocr import Aliased, Ocr, TextBox, Timed


class Counting(Ocr):
    def __init__(self, boxes=None):
        super().__init__()
        self.n = 0
        self.boxes = boxes if boxes is not None else [TextBox("12", 0.5, 0.5, 0.1, 0.1, 0.9)]

    def __call__(self, image, region=None):
        self.n += 1
        return list(self.boxes)

    def line(self, image, *, min_score=0.9):
        self.n += 1
        return "34"


def frame(color=(10, 20, 30)):
    return Image.new("RGB", (192, 108), color)


def test_same_pixels_hit_the_cache():
    inner = Counting()
    ocr = Timed(inner)
    assert ocr(frame()) == ocr(frame())
    assert inner.n == 1 and ocr.calls == 1 and ocr.hits == 1
    img = frame()
    img.putpixel((5, 5), (0, 0, 0))                 # 差一个像素就重新识别
    ocr(img)
    assert inner.n == 2


def test_region_key_uses_only_the_region_pixels_and_its_position():
    inner = Counting()
    ocr = Timed(inner)
    a, b = frame(), frame()
    b.putpixel((150, 100), (255, 0, 0))             # 区域外的像素变了不影响
    ocr(a, (0.0, 0.0, 0.5, 0.5))
    ocr(b, (0.0, 0.0, 0.5, 0.5))
    assert inner.n == 1
    ocr(a, (0.5, 0.0, 0.5, 0.5))                    # 同样的像素、不同位置:坐标不同,要重新识别
    assert inner.n == 2


def test_line_cache_only_for_small_images_and_by_threshold():
    inner = Counting()
    ocr = Timed(inner)
    small = Image.new("RGB", (64, 32))
    ocr.line(small)
    ocr.line(small)
    ocr.line(small, min_score=0.5)
    assert inner.n == 2
    big = Image.new("RGB", (800, 400))
    ocr.line(big)
    ocr.line(big)
    assert inner.n == 4


def test_empty_results_and_fake_recognizers_are_not_cached():
    empty = Counting(boxes=[])
    ocr = Timed(empty)
    ocr(frame())
    ocr(frame())
    assert empty.n == 2
    seen = []
    fake = Timed(lambda image, region=None: seen.append(1) or [])   # 测试用的假识别器按外部状态返回
    fake(frame())
    fake(frame())
    assert len(seen) == 2


def test_aliased_inner_ocr_is_cached():
    inner = Counting([TextBox("小星", 0.5, 0.5, 0.1, 0.1, 0.9)])
    ocr = Timed(Aliased(inner, {"小星": "开拓者"}))
    assert ocr(frame())[0].text == "开拓者" and ocr(frame())[0].text == "开拓者" and inner.n == 1


def test_cache_is_bounded():
    from cwagent.vision import ocr as module

    inner = Counting()
    ocr = Timed(inner)
    for i in range(module.CACHE_SIZE + 5):
        ocr(frame((i % 256, i // 256, 0)))
    assert len(ocr._cache) == module.CACHE_SIZE
    ocr(frame((0, 0, 0)))                              # 最早的那条已经被挤掉
    assert inner.n == module.CACHE_SIZE + 6

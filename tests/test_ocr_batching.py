"""识别模型按填充宽度并批:每块的输入和 rapidocr 原来的分批一样,结果逐字一致,推理次数变少(2026-12-18)。"""

from dataclasses import dataclass

import numpy as np
import pytest

from cwagent.vision import ocr as ocr_mod


@dataclass
class Out:
    imgs: list
    txts: tuple
    scores: tuple
    word_results: tuple
    elapse: float = 0.01


class FakeRec:
    """照 rapidocr 的 TextRecognizer 分批:按宽高比排序,每 rec_batch_num 块一批,批内补到最宽那块(至少 320 宽)。
    认出的「文字」是这块的编号加它被补到的宽度,这样能看出每块的输入是不是和原来一样。"""

    rec_image_shape = [3, 48, 320]

    def __init__(self):
        self.rec_batch_num = 6
        self.batches: list[int] = []

    def __call__(self, args):
        imgs = args.img
        ratios = [im.shape[1] / float(im.shape[0]) for im in imgs]
        order = np.argsort(np.array(ratios))
        res = [None] * len(imgs)
        for beg in range(0, len(imgs), self.rec_batch_num):
            chunk = order[beg:beg + self.rec_batch_num]
            wide = 320 / 48
            for i in chunk:
                wide = max(wide, ratios[i])
            self.batches.append(len(chunk))
            for i in chunk:
                res[i] = (f"{int(imgs[i][0, 0, 0])}@{int(48 * wide)}", 0.9)
        txts, scores = zip(*res)
        return Out(list(imgs), txts, scores, tuple([None] * len(imgs)))


def blocks(widths):
    return [np.full((48, w, 3), i, dtype=np.uint8) for i, w in enumerate(widths)]


@pytest.mark.parametrize("widths", [
    [100, 200, 150, 90, 300, 60, 120, 80, 250, 310, 40, 70, 200, 160],     # 全都窄于 320:并成一批
    [100, 900, 150, 90, 300, 60, 1200, 80, 250, 310, 400, 70, 2000, 160, 640, 50, 30],   # 夹着几块宽的
    [320] * 13 + [960] * 7,                                              # 同样宽的
])
def test_grouped_batches_give_the_same_padding_as_rapidocr(widths):
    from rapidocr.ch_ppocr_rec.typings import TextRecInput

    plain = FakeRec()
    want = plain(TextRecInput(img=blocks(widths)))
    grouped_inner = FakeRec()
    got = ocr_mod._GroupedRec(grouped_inner)(TextRecInput(img=blocks(widths)))
    assert got.txts == want.txts and len(got.scores) == len(widths)
    assert len(grouped_inner.batches) < len(plain.batches)
    assert grouped_inner.rec_batch_num == 6          # 借用后还原


def test_small_inputs_and_word_boxes_go_straight_through():
    from rapidocr.ch_ppocr_rec.typings import TextRecInput

    inner = FakeRec()
    rec = ocr_mod._GroupedRec(inner)
    rec(TextRecInput(img=blocks([100, 200, 900])))
    rec(TextRecInput(img=blocks([100] * 10), return_word_box=True))
    assert inner.batches == [3, 6, 4]


def test_real_engine_reads_a_shop_screen_exactly_like_rapidocr():
    """真模型(CPU):六十多块文字的商店画面,并批前后逐框文字和分数一样。"""
    from PIL import Image
    from rapidocr import RapidOCR

    image = Image.open("tests/fixtures/shop/names-3-2.jpg").convert("RGB")
    plain, grouped = RapidOCR(), RapidOCR()
    ocr_mod._group_rec(grouped)
    assert isinstance(grouped.text_rec, ocr_mod._GroupedRec)
    runs = {"plain": 0, "grouped": 0}

    class Counted:
        """数识别模型推理了几次。"""

        def __init__(self, inner, name):
            self.inner, self.name = inner, name

        def __call__(self, batch):
            runs[self.name] += 1
            return self.inner(batch)

        def __getattr__(self, key):
            return getattr(self.inner, key)

    for name, engine in (("plain", plain), ("grouped", grouped)):
        engine._load_rec_model()
        rec = engine.text_rec._inner if name == "grouped" else engine.text_rec
        rec.session = Counted(rec.session, name)
    a = plain(image, use_det=True, use_cls=False, use_rec=True)
    b = grouped(image, use_det=True, use_cls=False, use_rec=True)
    assert len(a.txts) > 30
    assert list(a.txts) == list(b.txts)
    assert np.allclose(a.scores, b.scores, atol=1e-4)
    # 回归检查:六十多块原来要推理 11 次,并批后只剩几次(按宽度分组);退回原样分批时这里会失败
    assert runs["plain"] >= 10 and runs["grouped"] * 2 <= runs["plain"]

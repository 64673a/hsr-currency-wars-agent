"""金币 OCR 边界处理与对局报表诊断段落(识别问题、跨局笔记、决策报错)的回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from cwagent.replay import report
from cwagent.vision.hud import _strip_gold_text, _trim_button_border, read_gold
from cwagent.vision.ocr import Ocr

GOLD_FIXTURES = Path(__file__).parent / "fixtures" / "gold"


class _FakeOcr:
    def __init__(self, line_results: list[str], box_results: list[str] | None = None):
        self._lines = list(line_results)
        self._boxes = list(box_results or [])
        self.line_calls = 0
        self.box_calls = 0

    def line(self, image: Image.Image) -> str:
        self.line_calls += 1
        return self._lines.pop(0) if self._lines else ""

    def __call__(self, image: Image.Image):
        self.box_calls += 1
        from cwagent.vision.ocr import TextBox

        txt = self._boxes.pop(0) if self._boxes else ""
        return [TextBox(txt, 0.5, 0.5, 0.1, 0.1, 0.9)] if txt else []


def _gold_image(width: int = 1920, height: int = 1080, *, bg: tuple[int, int, int] = (30, 30, 35)) -> Image.Image:
    """构造一张在 GOLD_AREA 里包含黄色金币图标与数字占位的合成图。"""
    img = Image.new("RGB", (width, height), bg)
    arr = np.asarray(img).copy()
    x0, y0 = int(0.822 * width), int(0.825 * height)
    coin_w, coin_h = max(8, int(24 * height / 1080)), max(8, int(24 * height / 1080))
    arr[y0:y0 + coin_h, x0:x0 + coin_w] = (240, 195, 50)
    # 右侧写一个浅色竖条当作数字区
    dx = x0 + coin_w + max(6, int(12 * height / 1080))
    arr[y0 + 2:y0 + coin_h - 2, dx:dx + max(4, int(14 * height / 1080))] = (245, 245, 245)
    return Image.fromarray(arr)


def test_strip_gold_text():
    assert _strip_gold_text(" 34 ") == 34
    assert _strip_gold_text("|36|") == 36
    assert _strip_gold_text("一5") == 5
    assert _strip_gold_text("1234") is None
    assert _strip_gold_text("abc") is None


def test_trim_button_border_dark_bg():
    gray = np.full((24, 40), 30, dtype=np.uint8)
    gray[:, 30:] = 90  # 右侧竖边框
    trimmed = _trim_button_border(gray, bg_med=30.0)
    assert trimmed.shape[1] == 30


def test_trim_button_border_light_bg():
    gray = np.full((24, 40), 220, dtype=np.uint8)
    gray[:, 32:] = 120  # 浅底按钮的深色竖边框
    trimmed = _trim_button_border(gray, bg_med=220.0)
    assert trimmed.shape[1] == 32


def test_read_gold_prefers_line_ocr_and_falls_back_to_mask():
    img = _gold_image()
    ocr = _FakeOcr(["36"])
    assert read_gold(img, ocr) == 36
    assert ocr.line_calls == 1
    assert ocr.box_calls == 0

    ocr_fb = _FakeOcr(["", ""], ["15"])
    assert read_gold(img, ocr_fb) == 15
    assert ocr_fb.box_calls == 1


def test_read_gold_scales_min_area_for_smaller_resolution():
    img = _gold_image(960, 540)
    ocr = _FakeOcr(["12"])
    assert read_gold(img, ocr) == 12


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
@pytest.mark.parametrize("name", ["1-shop", "3-shop", "7-shop", "9-shop", "14-dimmed", "17-dimmed", "54", "54-shop"])
def test_read_gold_on_real_crops(name, size):
    """1920x1080 实机截图的金币按钮(文件名是真实数字;shop 商店展开,dimmed 被弹窗压暗)。
    金币图标右侧的描边和按钮右边框都不能认成 1:3 曾读成 13,14 曾读成 141。"""
    image = Image.new("RGB", (1920, 1080))
    image.paste(Image.open(GOLD_FIXTURES / f"{name}.png"), (1564, 880))
    assert read_gold(image.resize(size, Image.LANCZOS), Ocr()) == int(name.split("-")[0])


def test_report_renders_issues_notes_and_errors(tmp_path: Path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "meta.json").write_text(json.dumps({"profile": "demo", "difficulty": "A6-1"}), encoding="utf-8")
    steps = [
        {
            "step": 12,
            "node": "1-1",
            "screen": "prepare",
            "decision": {
                "perception_issues": ["金币实际 5 误读为 15"],
                "notes": [{"kind": "教训", "title": "金币 OCR 核对", "content": "商店展开时对照截图右下角"}],
                "error": "标号只对应当前截图,只能用于一组操作的第一项",
            },
        }
    ]
    (run / "steps.jsonl").write_text("\n".join(json.dumps(s, ensure_ascii=False) for s in steps), encoding="utf-8")
    md = report.render(run)
    assert "## 识别问题(1 条)" in md
    assert "1-1 #12 金币实际 5 误读为 15" in md
    assert "## 跨局笔记(1 条)" in md
    assert "[教训] 金币 OCR 核对:商店展开时对照截图右下角" in md
    assert "## 决策报错(1 次)" in md
    assert "1-1 #12 标号只对应当前截图" in md

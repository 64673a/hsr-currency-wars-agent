"""读模板图片:路径里有中文也要能读(Windows 上 cv2.imread 读不了,2026-11-30)。"""

import cv2
import numpy as np

from cwagent.vision.files import imread


def test_imread_non_ascii_path(tmp_path):
    folder = tmp_path / "货币战争"
    folder.mkdir()
    image = np.zeros((8, 6, 3), np.uint8)
    image[:, :, 2] = 200
    ok, data = cv2.imencode(".png", image)
    assert ok
    (folder / "装备.png").write_bytes(data.tobytes())
    out = imread(folder / "装备.png")
    assert out is not None and out.shape == (8, 6, 3) and int(out[0, 0, 2]) == 200
    assert imread(folder / "装备.png", cv2.IMREAD_GRAYSCALE).shape == (8, 6)


def test_imread_missing_returns_none(tmp_path):
    assert imread(tmp_path / "没有.png") is None

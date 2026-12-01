"""读模板图片。

Windows 上 cv2.imread 读不了含中文等非 ASCII 字符的路径:不报错,直接返回 None。项目放在中文目录下时
装备模板一张都加载不进来,装备栏整局「认不出」,合成确认框、星核猎手角标也全都认不出(2026-11-30
另一台机器上的两局)。这里先按字节读进来再解码,任何路径都能用。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imread(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """和 cv2.imread 一样:返回 BGR(或按 flags)数组,文件不存在或解码失败时返回 None。"""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if data.size == 0:
        return None
    return cv2.imdecode(data, flags)

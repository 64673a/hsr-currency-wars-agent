"""战斗界面:剩余行动值和进度。

左侧行动顺序条里有一行特殊条目(左边是金色六边形图标):「⧗N | 数字」,N 是剩余回合数,
数字是当前回合剩余的行动值,1 回合 = 100(维护者告知,2026-11-14)。这一行的高度随行动顺序变化,
所以先按颜色找到六边形图标,再分别识别金色的回合数和白色的行动值。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .files import imread
from .hud import _ocr_mask
from .ocr import Ocr, TextBox

# 行动值条目往下找到 0.78:召唤物、敌人多时行动顺序条变长,条目会被挤到 0.72 左右(issue #6 的 3-2 截图约 0.717)
ROW_BOTTOM = 0.78
# 没开自动战斗时左下角的提示(M7A share/base/not_auto.png,各玩法通用;区域、门槛同 M7A)
AUTO_HINT = (0, 903, 144, 1023)      # 1920x1080 下的 (x0, y0, x1, y1)
AUTO_MATCH = 0.9
NOT_AUTO = Path(__file__).resolve().parents[1] / "assets" / "m7a" / "not_auto.png"


@lru_cache(maxsize=1)
def _not_auto() -> np.ndarray | None:
    return imread(NOT_AUTO)


def auto_off(image: Image.Image) -> bool:
    """战斗中游戏的自动战斗没开(奖励节点没有行动值条目,也照样能认)。"""
    template = _not_auto()
    if template is None:
        return False
    W, H = image.size
    x0, y0, x1, y1 = AUTO_HINT
    # 提示只有 16×17 像素。先把裁框取整再放大会偏半个像素,直接按浮点边界采样。
    box = (x0 * W / 1920, y0 * H / 1080, x1 * W / 1920, y1 * H / 1080)
    crop = image.resize((x1 - x0, y1 - y0), box=box).convert("RGB")
    area = cv2.cvtColor(np.asarray(crop), cv2.COLOR_RGB2BGR)
    _, score, _, _ = cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))
    return score >= AUTO_MATCH


def _row(image: Image.Image) -> np.ndarray | None:
    img = np.asarray(image.convert("RGB"))
    H, W = img.shape[:2]
    y0 = int(0.05 * H)
    strip = img[y0:int(ROW_BOTTOM * H), int(0.008 * W):int(0.032 * W)]
    hsv = cv2.cvtColor(strip, cv2.COLOR_RGB2HSV)
    mask = ((hsv[..., 0] >= 15) & (hsv[..., 0] <= 35) & (hsv[..., 1] >= 120) & (hsv[..., 2] >= 170)).astype(np.uint8)
    n, _, stats, cents = cv2.connectedComponentsWithStats(mask)
    s = H / 1080
    cand = [k for k in range(1, n) if 150 * s * s <= stats[k, cv2.CC_STAT_AREA] <= 800 * s * s
            and 0.6 <= stats[k, cv2.CC_STAT_WIDTH] / max(1, stats[k, cv2.CC_STAT_HEIGHT]) <= 1.6]
    if not cand:
        return None
    k = max(cand, key=lambda i: stats[i, cv2.CC_STAT_AREA])
    cy = int(cents[k][1]) + y0
    half = int(18 * s)
    return img[max(0, cy - half):cy + half, int(0.02 * W):int(0.095 * W)]


def has_marker(image: Image.Image) -> bool:
    """画面左侧有行动值条目,说明在战斗中(文字识别不到 HUD 时用)。"""
    return _row(image) is not None


def read_action_value(image: Image.Image, ocr: Ocr) -> int | None:
    """剩余行动值总数(回合数 × 100 + 当前回合剩余),认不出时返回 None。"""
    row = _row(image)
    if row is None:
        return None
    w = row.shape[1]
    hsv = cv2.cvtColor(row, cv2.COLOR_RGB2HSV)
    gold = hsv[:, int(w * 0.36):int(w * 0.52)]
    white = hsv[:, int(w * 0.56):int(w * 0.97)]
    g = ((gold[..., 0] >= 15) & (gold[..., 0] <= 40) & (gold[..., 1] >= 100) & (gold[..., 2] >= 160)).astype(np.uint8) * 255
    v = ((white[..., 2] >= 200) & (white[..., 1] <= 60)).astype(np.uint8) * 255
    rounds = re.sub(r"\D", "", _ocr_mask(ocr, g).replace("O", "0").replace("o", "0").replace("I", "1").replace("l", "1"))
    value = re.sub(r"\D", "", _ocr_mask(ocr, v).replace("O", "0").replace("o", "0"))
    if not rounds or not value or len(rounds) > 1 or len(value) > 3:
        return None
    total = int(rounds) * 100 + int(value)
    return total if int(value) <= 100 else None


def read_progress(boxes: list[TextBox]) -> int | None:
    """顶部节点号旁的进度百分比。"""
    for b in boxes:
        if b.y < 0.06 and 0.3 < b.x < 0.5:
            m = re.search(r"(\d{1,3})%$", b.text)
            if m and int(m.group(1)) <= 100:
                return int(m.group(1))
    return None


def _steady(values: list[int]) -> int:
    """头尾各取三次读数的中位数:单次误读(2026-11-16 实机常见「104 → 6 → 90」)不影响结果。"""
    return sorted(values)[len(values) // 2]


def summarize(curve: list[tuple[int | None, int | None]]) -> str:
    """一场战斗的行动值 / 进度采样 → 给模型看的一行。只给首尾,不给中间的跳变。

    中间的跳变不能拿来推阵亡:2026-11-16 两局实机里单次下降 ≥35 的十几处,要么是一次误读(下一秒又回到原值),
    要么是大招动画挡住、几十秒没读到;唯一认出阵亡横幅的那场一次行动值都没读到。阵亡只认横幅(battle_watch)。
    """
    av = [a for a, _ in curve if a is not None]
    pr = [p for _, p in curve if p is not None]
    parts = []
    if pr:
        parts.append(f"进度 {pr[0]}% → 最后读到 {pr[-1]}%")
    if av:
        # 读的是剩余行动值:赢了的那场,最后读到的数就是赢时的余量(battle_line 改写成「赢时约剩」)
        parts.append(f"剩余行动值 开打 {_steady(av[:3])},最后读到 {_steady(av[-3:])}")
    return ";".join(parts) if parts else "没有读到行动值和进度"

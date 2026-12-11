"""欢愉的阿哈:左上面板、点开面板后的阿哈详情卡、把阿哈装备拖给阿哈时的合成确认框。

机制(2026-12-11 实机 2-2,5 欢愉):阿哈开局穿着 3 件随机简易装备,欢愉 5 / 6 / 8 档分别开 2 / 3 / 4 个装备栏,没开的
格子带锁(锁下面隐约能看到装备)。商店里只有激活欢愉才会出现装备卡,卖的装备都是阿哈装备(维护者),阿哈·简易武装箱
开出来的也是阿哈装备;阿哈装备右下角是粉色面具角标,只能拖给阿哈。拖到面板上会和标着「可合成」的那一格(第一件还是
简易装备的格子)合成,弹出「A + B = C」确认框,贴在面板旁边。面板下面的「有装备可合成」指阿哈身上还有能合成的
简易装备,左上面板合集满了(4 块)时不显示(维护者),所以程序不靠它,点开面板读详情卡。

点阿哈面板会弹出阿哈详情卡(商店开着时会自动收起):星级、6 项属性、说明,底部是装备格。卡上的装备格约 72x72,
装备模板认得出;锁着的格子按锁的模板认。实机只见过 3 格的样子,4 格(8 欢愉)时格子往哪边排还没见过,所以按候选位置
逐个看有没有方框。阿哈身上的装备整局固定(维护者),只有交给阿哈合成、阿哈小道具、投资策略会改,欢愉升档会开新格子,
所以程序整局读一次,之后按合成确认框更新,遇到这几种情况再读。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .equipment import EquipmentReader, _bgr, family, occupied
from .files import imread
from .ocr import TextBox, find

# 阿哈面板(欢愉召唤阿哈后在棋盘左上方的深红横条):商店展开时只认只有一块面板时的位置(2026-11-19 那局 126 张备战截图:
# 有面板时这块区域红色占 0.26~0.5,没有时 0~0.03);商店收起时左上的面板合集(开拓商店、奇兽花园、欢愉、幻月游戏·愿力)
# 最多 4 块、上下顺序不固定、4 块时每块压窄(2026-12-04 实测),在整个合集范围里按行找红色横条
TRAIT = "欢愉"
AHA_PANEL_OPEN = (0.235, 0.348, 0.36, 0.393)
PANEL_AREA = (0.15, 0.12, 0.36, 0.45)       # 商店收起时面板合集的范围(x0, y0, x1, y1)
AHA_RED = 0.15                               # 商店展开时固定区域里红色像素的比例门槛
ROW_RED = 0.25                               # 合集里一行有这么多(深)红色像素算面板的一行:实机有阿哈时 0.66~0.70,
PANEL_MIN_H = 0.03                           # 没有时最高 0.32 且连不成横条;红色横条至少这么高(归一化)

CARD_TITLE = (0.34, 0.06, 0.08, 0.05)        # 详情卡标题「阿哈」所在区域
CARD_SLOT_Y = 571                            # 详情卡装备格中心的 y(像素,1920x1080)
CARD_SLOT_X = (674, 761, 848, 935, 1022)     # 装备格中心的候选 x:3 格时是后三个
CARD_NEXT = "^可合成$"                        # 标在下一件阿哈装备要合成的那一格上方
LOCK = Path(__file__).resolve().parents[1] / "assets" / "equipment" / "aha-lock.png"
LOCK_SCORE = 0.7                             # 锁的模板:锁着的格子 1.0,装备格子最高 0.46(只有一张锁的样张)

# 合成确认框:贴在阿哈面板旁边(面板在合集里的位置不固定),在整个左半边找 ✓。框里三个图标相对 ✓ 的位置
# (2026-12-11 实机和 CurrencyWarsKit 的 3-2 截图一致:✓ 在 (494, 381),图标在 (303 / 408 / 512, 303))
CONFIRM_AREA = (150, 120, 960, 760)
CONFIRM_ICONS = ((-191, -78), (-86, -78), (18, -78))


def _red(area: np.ndarray) -> np.ndarray:
    r, g, b = area[..., 0].astype(int), area[..., 1].astype(int), area[..., 2].astype(int)
    return (r > 110) & (r > g + 45) & (r > b + 25)


def _maroon(area: np.ndarray) -> np.ndarray:
    """深红也算:面板底色是暗酒红 (104,41,52) 一类,阿哈的脸是橙色。"""
    r, g, b = area[..., 0].astype(int), area[..., 1].astype(int), area[..., 2].astype(int)
    return (r > 70) & (r > g + 30) & (r > b + 15)


def aha_panel(image: Image.Image, shop_open: bool) -> tuple[float, float, float, float] | None:
    """阿哈面板的中心和宽高(归一化),没有面板返回 None。"""
    rgb = np.asarray(image.convert("RGB"))
    h, w = rgb.shape[:2]
    if shop_open:
        x0, y0, x1, y1 = AHA_PANEL_OPEN
        area = rgb[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]
        if area.size == 0 or float(_red(area).mean()) < AHA_RED:
            return None
        return (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
    x0, y0, x1, y1 = PANEL_AREA
    top, left = int(y0 * h), int(x0 * w)
    area = rgb[top:int(y1 * h), left:int(x1 * w)]
    if area.size == 0:
        return None
    red = _maroon(area)
    rows = red.mean(axis=1) >= ROW_RED
    best, start = (0, 0), None
    for i, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    if best[1] - best[0] < PANEL_MIN_H * h:
        return None
    cols = red[best[0]:best[1]].mean(axis=0) >= ROW_RED
    xs = np.flatnonzero(cols)
    if xs.size == 0:
        return None
    px0, px1 = (left + int(xs[0])) / w, (left + int(xs[-1]) + 1) / w
    py0, py1 = (top + best[0]) / h, (top + best[1]) / h
    return (px0 + px1) / 2, (py0 + py1) / 2, px1 - px0, py1 - py0


@dataclass
class AhaSlot:
    name: str | None          # 认不出或锁着、空着时为 None
    locked: bool = False
    empty: bool = False
    next: bool = False        # 标着「可合成」:下一件阿哈装备和这一格合成


@dataclass
class AhaCard:
    slots: list[AhaSlot]

    def target(self, book=None) -> AhaSlot | None:
        """下一件阿哈装备会和哪一格合成:标着「可合成」的那格;没读到标签时取第一件没锁的简易装备。"""
        marked = next((s for s in self.slots if s.next), None)
        if marked is not None or book is None:
            return marked
        return next((s for s in self.slots if not s.locked and s.name and book.category(s.name) == "简易装备"), None)

    def merged(self, product: str, book=None) -> bool:
        """交进去的阿哈装备和下一格合成了 product:这一格换成成品,「可合成」移到下一件还是简易装备、没锁的格子
        (2026-12-11 实机:合成后标签从第 1 格移到第 2 格)。不知道是哪一格合成的返回 False(要重新读详情卡)。"""
        slot = self.target(book)
        if slot is None:
            return False
        slot.name, slot.next = product, False
        nxt = self.target(book)
        if nxt is not None:
            nxt.next = True
        return True


def card_open(boxes: list[TextBox]) -> bool:
    return find(boxes, "^阿哈$", region=CARD_TITLE) is not None and find(boxes, "^推荐$") is not None


def read_card(image: Image.Image, boxes: list[TextBox], reader: EquipmentReader) -> AhaCard | None:
    """阿哈详情卡底部的装备格;卡没打开返回 None。"""
    if not card_open(boxes):
        return None
    img = _bgr(image)
    lock = imread(str(LOCK), cv2.IMREAD_GRAYSCALE)
    label = find(boxes, CARD_NEXT, region=(0.3, 0.43, 0.3, 0.07))
    slots: list[tuple[int, AhaSlot]] = []
    for cx in CARD_SLOT_X:
        if not occupied(img, cx, CARD_SLOT_Y):
            continue
        cell = img[CARD_SLOT_Y - 36:CARD_SLOT_Y + 36, cx - 36:cx + 36]
        gray = cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY)
        if lock is not None and float(cv2.matchTemplate(gray, lock, cv2.TM_CCOEFF_NORMED).max()) >= LOCK_SCORE:
            slots.append((cx, AhaSlot(None, locked=True)))
            continue
        key, _, _ = reader.identify(cell)
        name = family(reader.names[key]) if key else None
        empty = key is None and float(gray[12:60, 12:60].std()) < 12      # 空格只有暗底
        slots.append((cx, AhaSlot(name, empty=empty)))
    if not slots:
        return None
    if label is not None:
        cx, slot = min(slots, key=lambda s: abs(s[0] / 1920 - label.x))
        if abs(cx / 1920 - label.x) < 0.03:
            slot.next = True
    return AhaCard([s for _, s in slots])


def describe(card: AhaCard, book=None) -> str:
    """「1 火力风暴潮;2 轮滑鞋 ← 下一件阿哈装备和它合成;3 锁着」。"""
    target = card.target(book)
    parts = []
    for n, s in enumerate(card.slots, start=1):
        text = "锁着" if s.locked else "空" if s.empty else s.name or "认不出"
        if s is target:
            text += " ← 下一件阿哈装备和它合成"
        parts.append(f"{n} {text}")
    return ";".join(parts)


def read_confirm(image: Image.Image, confirm: tuple[float, float], reader: EquipmentReader) -> list[str | None]:
    """阿哈合成确认框里的「A + B = C」三件(名字去掉「·特权」,认不出为 None)。confirm 是 ✓ 的归一化坐标。"""
    img = _bgr(image)
    cx, cy = round(confirm[0] * 1920), round(confirm[1] * 1080)
    out: list[str | None] = []
    for dx, dy in CONFIRM_ICONS:
        x, y = cx + dx, cy + dy
        cell = img[y - 36:y + 36, x - 36:x + 36]
        key = reader.identify(cell)[0] if cell.shape[:2] == (72, 72) else None
        out.append(family(reader.names[key]) if key else None)
    return out

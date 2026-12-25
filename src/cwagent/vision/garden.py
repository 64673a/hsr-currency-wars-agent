"""奇兽花园:「选择奇美拉」弹窗、奇美拉详情面板,以及备战界面左上的花园面板(奇美能量)。

布局取自 2026-11-30 那局(20261130-203219,1-1)的整屏识别,列的范围按 M7A 的 GARDEN_COLUMNS(1920 宽)换算:
- 弹窗三张卡,卡名约 y 0.372,名字上方是效果说明(可能折成两行,约 y 0.30~0.33);
- 部分奇美拉卡下有「详情」(约 y 0.422),「金币」这类通用奇美拉没有;
- 点「详情」后右侧弹出面板:名字、「奇美拉」、效果、一句台词(以引号开头),角色专属奇美拉在效果和台词之间
  还有「连携效果」和连携说明,普通奇美拉没有「连携效果」。第一张卡的详情面板会盖住顶部「奇兽花园 / 选择奇美拉」,
  第二张卡会盖住第三张卡;点棋盘空白处 (0.5, 0.71) 关掉(那局模型这样关过);
- 左下「收起」先收起弹窗看棋盘(M7A:收起后备战界面左上出现「展开」,点它重新打开);右侧「确认选择」;
- 备战界面左上的花园面板:没招到奇美拉时写「当前没有任何奇美拉」,右边「0/4」是奇美能量 / 招聘一次要的能量。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .ocr import TextBox, find

COLUMNS = ((0.231, 0.433), (0.444, 0.646), (0.656, 0.859))
NAME_Y = (0.345, 0.400)
EFFECT_Y = (0.255, 0.352)
DETAIL_Y = (0.400, 0.445)
DETAIL_CLOSE = (0.5, 0.71)        # 关掉详情面板:点棋盘空白处
DETAIL_TAG = "^奇美拉$"
DETAIL_TAG_REGION = (0.20, 0.04, 0.80, 0.14)  # 详情面板顶部名字下方的「奇美拉」标签(约 y 0.094)
LINK = "^连携效果$"
QUOTE = re.compile(r"^[“”\"「『]")
ENERGY_REGION = (0.15, 0.24, 0.20, 0.08)      # 花园面板(x, y, 宽, 高)
NO_CHIMERA = "当前没有任何奇美拉"


@dataclass
class Chimera:
    index: int                    # 从左到右,从 1 开始
    name: str | None              # 读不出时为 None
    effect: str
    x: float                      # 卡名位置(点它选中)
    y: float
    detail: tuple[float, float] | None = None    # 「详情」按钮;部分通用奇美拉没有


def _in(b: TextBox, x0: float, x1: float, y0: float, y1: float) -> bool:
    return x0 <= b.x <= x1 and y0 <= b.y <= y1


def read_options(boxes: list[TextBox]) -> list[Chimera]:
    """弹窗里的几张卡(详情面板打开时第三张会被盖住,读之前先关面板)。"""
    out = []
    for i, (x0, x1) in enumerate(COLUMNS, 1):
        names = [b for b in boxes if _in(b, x0, x1, *NAME_Y) and not re.search(r"[\d%]", b.text)]
        effect = "".join(b.text for b in sorted((b for b in boxes if _in(b, x0, x1, *EFFECT_Y)), key=lambda b: (b.y, b.x))
                         if b.text not in ("x", "十", "+", "×"))
        details = [b for b in boxes if _in(b, x0, x1, *DETAIL_Y) and b.text == "详情"]
        if not names and not effect:
            continue
        name = names[0] if names else None
        cx, cy = (name.x, name.y) if name else ((x0 + x1) / 2, 0.372)
        out.append(Chimera(i, name.text if name else None, effect, cx, cy,
                           (details[0].x, details[0].y) if details else None))
    return out


def detail_tag(boxes: list[TextBox]) -> TextBox | None:
    """详情面板顶部名字下方的「奇美拉」标签(普通与角色专属奇美拉都有)。"""
    return find(boxes, DETAIL_TAG, region=DETAIL_TAG_REGION)


def detail_open(boxes: list[TextBox]) -> bool:
    """奇美拉详情面板是否开着:角色专属有「连携效果」,普通奇美拉没有「连携效果」但有顶部「奇美拉」标签。"""
    return find(boxes, LINK) is not None or detail_tag(boxes) is not None


def read_detail(boxes: list[TextBox]) -> tuple[str, str] | None:
    """打开的详情面板:返回(效果, 连携效果);普通奇美拉没有连携效果时第二项为空串,没有面板返回 None。
    面板左边缘约在「连携效果」或顶部「奇美拉」标签左边 0.05。"""
    label = find(boxes, LINK)
    if label is not None:
        x0, x1 = label.x - 0.05, label.x + 0.22
        inside = sorted((b for b in boxes if x0 <= b.x <= x1 and 0.12 <= b.y <= label.y + 0.15 and b is not label),
                        key=lambda b: (b.y, b.x))
        effect = "".join(b.text for b in inside if b.y < label.y - 0.02)
        link = []
        for b in inside:
            if b.y <= label.y + 0.02:
                continue
            if QUOTE.match(b.text):
                break
            link.append(b.text)
        return effect, "".join(link)
    tag = detail_tag(boxes)
    if tag is None:
        return None
    x0, x1 = tag.x - 0.05, tag.x + 0.22
    y0, y1 = max(0.13, tag.y + 0.03), tag.y + 0.20
    inside = sorted((b for b in boxes if x0 <= b.x <= x1 and y0 <= b.y <= y1), key=lambda b: (b.y, b.x))
    effect = []
    for b in inside:
        if QUOTE.match(b.text):
            break
        if b.text in ("x", "十", "+", "×"):
            continue
        effect.append(b.text)
    return "".join(effect), ""


def energy(boxes: list[TextBox]) -> tuple[int, int] | None:
    """备战界面左上花园面板里的「奇美能量 / 招聘一次要的能量」。读不到返回 None。"""
    x, y, w, h = ENERGY_REGION
    for b in boxes:
        m = re.fullmatch(r"(\d+)/(\d+)", b.text)
        if m and x <= b.x <= x + w and y <= b.y <= y + h:
            return int(m.group(1)), int(m.group(2))
    return None


def describe(options: list[Chimera], details: dict[str, tuple[str, str]], *, refresh: TextBox | None = None) -> str:
    """给模型的选项清单:卡名坐标、效果,读过详情的附上连携效果。"""
    if not options:
        return ""
    lines = ["## 程序读到的奇美拉(从左到右;坐标是卡名位置,点名字选中,再点「确认选择」)"]
    for c in options:
        effect = c.effect or (details[c.name][0] if c.name in details else "")
        text = f"{c.index}. {c.name or '认不出'} ({c.x:.3f},{c.y:.3f}):{effect or '(效果没读出)'}"
        if c.name in details:
            _, link = details[c.name]
            text += f" 连携效果:{link}" if link else "(无连携效果)"
        elif c.detail is None:
            text += "(这张卡没有「详情」)"
        else:
            text += f"(详情没读到,「详情」在 ({c.detail[0]:.3f},{c.detail[1]:.3f}))"
        lines.append(text)
    if refresh is not None:
        lines.append(f"弹窗里有「{refresh.text}」({refresh.x:.3f},{refresh.y:.3f})")
    return "\n".join(lines)


def refresh_button(boxes: list[TextBox]) -> TextBox | None:
    """5 档起可以刷新 1 次:弹窗里的「刷新」按钮(还没实机见过,按文字找)。"""
    return find(boxes, "刷新", region=(0.2, 0.42, 0.7, 0.14))

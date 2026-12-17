"""备战席里的武装箱等道具(卡面下方写着「开启」)和点开后的选择面板。

点道具弹出「<道具名> 请选择1个」面板,4 个选项(如以太钻头、折叠小刀、量产型装甲、幸运星),选项名在 y≈0.31;
点棋盘空白处可以不选、收起面板,道具留着(2026-11-14 实测)。所以可以先看选项再决定什么时候开(维护者:
屯着武装箱,等别的渠道拿到配方的一半,再开箱选另一半)。
"""

from __future__ import annotations

from dataclasses import replace

from .board import BENCH_X
from .ocr import TextBox, find

CLOSE_POINT = (0.75, 0.5)     # 棋盘右侧空白处:不选、收起面板


def item_slots(boxes: list[TextBox]) -> list[int]:
    """备战席里有道具的格子(从 1 开始)。"""
    out = []
    for b in boxes:
        if b.text == "开启" and 0.8 < b.y < 0.93:
            i = min(range(len(BENCH_X)), key=lambda k: abs(BENCH_X[k] - b.x))
            if abs(BENCH_X[i] - b.x) < 0.03:
                out.append(i + 1)
    return sorted(set(out))


PROMPT_REGION = (0.32, 0.03, 0.42, 0.17)     # 面板顶上「<道具名> 请选择1个」(实测 0.535, 0.091)
OPTION_Y = (0.26, 0.35)                     # 选项名(实测 y≈0.31)
HIRING_NAME_Y = (0.337, 0.372)              # 5 费聘用书:卡上方三行是羁绊,角色名在卡底金色条里(y≈0.352)
ARMORY_Y = (0.282, 0.333)                   # 武装箱的四个装备名
SIMPLE_ARMORY_X = (0.308, 0.460, 0.611, 0.762)
NOT_OPTION = ("详情", "打开商店", "有商品可购买", "开拓商店")   # 面板外露着的羁绊商店入口等
FIXES = {"产型装甲": "量产型装甲"}           # 简易武装箱四格时「量」常漏读,只修这一个核对过的名字


def read_panel(boxes: list[TextBox]) -> tuple[str, list[TextBox]] | None:
    """选择面板:(道具名, 选项的文字框);没有面板时返回 None。

    武装箱弹出时标题比四张卡先出来:简易武装箱要四个选项都在、各在自己那一列,否则选项先给空的,
    调用方接着等下一眼,不选到动画中的卡或背后的东西。以下几处(聘用书的名字行、武装箱的选项行和列、
    「量」漏读)取自外部分叉 R5 的实机修正,列坐标和我们记录的实测一致。"""
    prompt = find(boxes, "^请选择", region=PROMPT_REGION)
    if prompt is None:
        return None
    title = next((b.text for b in boxes if 0 < prompt.y - b.y < 0.06 and abs(b.x - prompt.x) < 0.12), "道具")
    low, high = HIRING_NAME_Y if "聘用书" in title else OPTION_Y
    options = [b for b in boxes if low < b.y < high and 0.2 < b.x < 0.85 and len(b.text) >= 2
               and not any(word in b.text for word in NOT_OPTION) and not b.text.strip().startswith(("×", "x", "X", "¥"))]
    if "武装箱" in title:
        options = [b for b in options if ARMORY_Y[0] < b.y < ARMORY_Y[1] and not b.text.strip().isdigit()]
        if "简易武装箱" in title:
            ordered = sorted(options, key=lambda b: b.x)
            if len(ordered) != 4 or any(abs(x - b.x) > 0.055 for x, b in zip(SIMPLE_ARMORY_X, ordered)):
                options = []
            else:
                options = [replace(b, text=FIXES.get(b.text, b.text)) for b in ordered]
    return title, sorted(options, key=lambda b: b.x)

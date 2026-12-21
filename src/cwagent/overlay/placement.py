"""悬浮窗放在哪:按游戏客户区和它所在显示器的工作区算(纯函数,物理像素)。

- 自动(auto):客户区左边或右边空出的宽度放得下面板,就贴在旁边、和客户区一样高,不挡游戏;放不下才叠进游戏里。
- 旁边(beside):同上,放不下时也叠进游戏里。
- 游戏里(inside):靠右,从顶栏下面开始(1080p 下 y 112),底边留一点边距。羁绊列表在左边,看局势要对着它看,所以不放左边。
叠进游戏时要求悬浮窗不会进截图(allow_inside),否则不显示。
"""

from __future__ import annotations

from dataclasses import dataclass

from .render import WIDTH

TOP_BAR = 112      # 1080p 下游戏顶栏的高度
MARGIN = 16


@dataclass(frozen=True)
class Place:
    x: int
    y: int
    max_height: int
    scale: float          # 面板的缩放(游戏缩放 × 大小设置)
    beside: bool          # 贴在游戏旁边(不挡游戏)


def place(client: tuple[int, int, int, int], work: tuple[int, int, int, int], *, position: str = "auto",
          size: float = 1.0, allow_inside: bool = True) -> Place | None:
    """client:客户区 (左, 上, 宽, 高);work:显示器工作区 (左, 上, 右, 下)。"""
    left, top, w, h = client
    if w < 320 or h < 240:
        return None
    game = h / 1080
    scale = game * size
    pw, margin = round(WIDTH * scale), round(MARGIN * game)
    if position in ("auto", "beside"):
        room_left = left - work[0]
        room_right = work[2] - (left + w)
        need = pw + 2 * margin
        if max(room_left, room_right) >= need:
            x = left - margin - pw if room_left >= room_right else left + w + margin
            y = max(work[1], top)
            return Place(x, y, max(1, min(top + h, work[3]) - y), scale, True)
    if not allow_inside:
        return None
    x = left + w - margin - pw
    y = top + round(TOP_BAR * game)
    return Place(x, y, max(1, top + h - margin - y), scale, False)

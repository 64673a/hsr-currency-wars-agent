"""把悬浮窗的内容(state.View)画成一张带透明通道的图(Pillow),窗口层再把它贴到屏幕上。

尺寸按 1080p 设计(宽 560、正文 15px),scale 一起缩放。宽度固定、高度跟内容走,最高 max_height。
放不下时先把操作栏压成 3 行(上一个已完成、进行中、下一个待运行,不显示理由),还放不下才从末尾截断笔记。
加载圈不在这里转:render 返回它的位置,动画时窗口层在缓存的图上只重画那一小块(spinner)。
"""

from __future__ import annotations

import functools
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .state import ActionView, View

WIDTH = 560                    # 1080p 下的宽度
MIN_HEIGHT = 120
THINKING_LINES = 4

TEXT = (238, 240, 248)
ACCENT = (167, 139, 250)
OK = (110, 205, 150)
FAIL = (240, 120, 120)
PAUSE = (240, 180, 90)
BG = (14, 16, 26)

NO_LINE_START = set(",。、;:?!)」』】》,.;:?!)%…")

# 微软雅黑(Windows);Mac 上预览和测试用冬青黑体 / 苹方;都没有时用 Pillow 自带字体(没有中文字形,只用于测试排版)
FONT_CANDIDATES = [
    Path("C:/Windows/Fonts/msyh.ttc"), Path("C:/Windows/Fonts/msyh.ttf"), Path("C:/Windows/Fonts/simhei.ttf"),
    Path("/System/Library/Fonts/Hiragino Sans GB.ttc"), Path("/System/Library/Fonts/PingFang.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
]


@functools.cache
def font_path() -> str | None:
    for p in FONT_CANDIDATES:
        if p.is_file():
            return str(p)
    return None


@functools.lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    path = font_path()
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


@functools.lru_cache(maxsize=8192)
def _char_width(size: int, ch: str) -> float:
    return _font(size).getlength(ch)


def _tokens(text: str) -> list[str]:
    """按字切开,英文单词和数字连在一起不拆。"""
    out: list[str] = []
    for ch in text:
        if out and ch.isascii() and ch.isalnum() and out[-1][-1].isascii() and out[-1][-1].isalnum():
            out[-1] += ch
        else:
            out.append(ch)
    return out


@functools.lru_cache(maxsize=512)
def wrap(text: str, size: int, width: int) -> tuple[str, ...]:
    """中文按字折行(没有空格),英文单词和数字不拆开,行首不放标点。宽度按每个字的宽度累加(比反复量整行快得多)。"""
    lines: list[str] = []
    for para in text.split("\n"):
        cur, w = "", 0.0
        for tok in _tokens(para):
            tw = sum(_char_width(size, c) for c in tok)
            if not cur or w + tw <= width or tok in NO_LINE_START:
                cur, w = cur + tok, w + tw
                continue
            lines.append(cur.rstrip())
            cur = tok.lstrip()
            w = sum(_char_width(size, c) for c in cur)
        lines.append(cur.rstrip())
    return tuple(lines)


def compact_window(actions: list[ActionView]) -> list[ActionView]:
    """操作栏压成 3 行时显示哪几条:以进行中的那条为中心,前后补齐到 3 条。
    没有进行中的:有失败的停在失败那条,还没开始显示前 3 条,全部做完显示最后 3 条。"""
    if len(actions) <= 3:
        return list(actions)
    states = [a.state for a in actions]
    if "running" in states:
        cur = states.index("running")
    elif "failed" in states:
        cur = states.index("failed")
    elif "done" not in states:
        cur = 0
    elif "pending" in states:
        cur = states.index("pending")
    else:
        cur = len(actions) - 1
    lo = max(0, min(cur - 1, len(actions) - 3))
    return actions[lo:lo + 3]


@dataclass
class Spinner:
    x: int
    cy: int
    r: int
    width: int


@dataclass
class Rendered:
    image: Image.Image
    spinners: list[Spinner] = field(default_factory=list)
    compact_actions: bool = False      # 操作栏压成了 3 行
    notes_cut: int = 0                 # 笔记截掉的字数


@dataclass
class Style:
    scale: float = 1.0
    opacity: float = 0.9               # 底色不透明度
    footer: str = ""                   # 底栏(停止、切换热键)

    def px(self, v: float) -> int:
        return max(1, round(v * self.scale))


class _Layout:
    """先排版(记下要画的东西和总高度),再决定压不压缩、截不截断,最后一次画出来。"""

    def __init__(self, style: Style, width: int):
        self.s = style
        self.w = width
        self.pad = style.px(16)
        self.inner = width - 2 * self.pad
        self.body, self.small, self.head = style.px(15), style.px(13), style.px(16)
        self.lh, self.lhs = style.px(23), style.px(20)
        self.ops: list[tuple] = []
        self.y = self.pad
        self.spinners: list[Spinner] = []
        self.compact_actions = False
        self.notes_cut = 0

    def text(self, x, t, size, color, alpha=255):
        self.ops.append(("text", x, self.y, t, size, (*color, alpha)))

    def section(self, title: str, right: str = "", accent: bool = False):
        self.ops.append(("line", self.pad, self.y, self.w - self.pad))
        self.y += self.s.px(8)
        self.text(self.pad, title, self.small, ACCENT if accent else TEXT, 255 if accent else 110)
        if right:
            self.ops.append(("rtext", self.w - self.pad, self.y, right, self.small, (*TEXT, 90)))
        self.y += self.lhs + self.s.px(2)

    def paragraph(self, text: str, size: int, line_h: int, color, alpha=255, indent=0, limit=None):
        lines = wrap(text, size, self.inner - indent)
        if limit is not None:
            lines = lines[-limit:]
        for line in lines:
            self.text(self.pad + indent, line, size, color, alpha)
            self.y += line_h


def _header(lay: _Layout, view: View, now: float) -> None:
    s = lay.s
    color = {"busy": ACCENT, "pause": PAUSE, "end": TEXT}.get(view.tone, TEXT)
    dot = s.px(8)
    lay.ops.append(("dot", lay.pad, lay.y + s.px(7), dot, (*color, 255 if view.tone != "end" else 140)))
    status = view.status
    if view.since:
        status += f" · {max(0, int(now - view.since))} 秒"
    lay.text(lay.pad + dot + s.px(8), status, lay.head, PAUSE if view.tone == "pause" else TEXT)
    if view.where:
        lay.ops.append(("rtext", lay.w - lay.pad, lay.y, view.where, lay.head, (*TEXT, 160)))
    lay.y += lay.lh
    meta = " · ".join(x for x in (view.meta, view.stop_note) if x)
    if meta:
        lay.text(lay.pad, meta, lay.small, TEXT, 110)
        lay.y += lay.lhs
    lay.y += s.px(8)


def _actions(lay: _Layout, view: View, compact: bool) -> None:
    s = lay.s
    done = sum(a.state == "done" for a in view.actions)
    lay.section("操作" + (" · 上一轮" if view.previous else ""), f"{done}/{len(view.actions)}")
    fade = 130 if view.previous else 255
    indent = s.px(22)
    for a in compact_window(view.actions) if compact else view.actions:
        color = {"done": OK, "running": ACCENT, "failed": FAIL}.get(a.state, TEXT)
        cy = lay.y + lay.lh // 2
        if a.state == "running" and not view.previous:
            lay.spinners.append(Spinner(lay.pad + s.px(1), cy, s.px(6), max(2, s.px(2))))
        else:
            lay.ops.append(("mark", lay.pad, cy, a.state, color))
        dim = a.state in ("pending", "skipped")
        text = a.text + ("(没执行)" if a.state == "skipped" else "")
        lay.text(lay.pad + indent, text, lay.body, TEXT, min(fade, 150) if dim else fade)
        lay.y += lay.lh
        if not compact and a.reason:
            lay.paragraph(a.reason, lay.small, lay.lhs, TEXT, min(fade, 150), indent=indent)
        if not compact:
            lay.y += s.px(4)
    lay.y += s.px(2)


def _layout(view: View, style: Style, width: int, now: float, *, compact: bool, notes_room: int | None):
    lay = _Layout(style, width)
    _header(lay, view, now)
    if not view.battle:
        if view.thinking:
            lay.section("思考")
            tail = view.thinking[-THINKING_LINES * 60:]
            lay.paragraph(tail, lay.small, lay.lhs, TEXT, 150, limit=THINKING_LINES)
            lay.y += style.px(6)
        if view.analysis:
            lay.section("局势" + (" · 上一轮" if view.previous else ""))
            lay.paragraph(view.analysis, lay.body, lay.lh, TEXT, 130 if view.previous else 255)
            lay.y += style.px(6)
        if view.actions:
            _actions(lay, view, compact)
        if view.alternatives:
            lay.section("没采用的做法")
            for alt in view.alternatives:
                lay.paragraph("· " + alt, lay.small, lay.lhs, TEXT, 150)
            lay.y += style.px(6)
        if view.notes:
            lay.section("笔记", f"第 {view.notes_step} 步更新" if view.notes_step else "")
            lines = wrap(view.notes, lay.small, lay.inner)
            cut = 0
            if notes_room is not None and len(lines) > notes_room:
                keep = max(1, notes_room) - 1
                cut = sum(len(x) for x in lines[keep:])
                lines = lines[:keep] + (f"…… 还有 {cut} 字",)
            for line in lines:
                lay.text(lay.pad, line, lay.small, TEXT, 175)
                lay.y += lay.lhs
            lay.notes_cut = cut
    if style.footer:
        lay.y += style.px(6)
        lay.text(lay.pad, style.footer, lay.small, TEXT, 100)
        lay.y += lay.lhs
    lay.y += lay.pad
    return lay


def render(view: View, style: Style | None = None, *, max_height: int = 950, now: float | None = None,
           compact: bool = False) -> Rendered:
    """compact:只画状态行(热键切到精简、或战斗中)。"""
    import time

    style = style or Style()
    now = time.time() if now is None else now
    width = style.px(WIDTH)
    if compact:
        view = View(status=view.status, tone=view.tone, since=view.since, where=view.where, battle=True)
        lay = _layout(view, Style(style.scale, style.opacity, ""), width, now, compact=False, notes_room=None)
    else:
        lay = _layout(view, style, width, now, compact=False, notes_room=None)
        squeezed = False
        if lay.y > max_height and len(view.actions) > 3:
            lay = _layout(view, style, width, now, compact=True, notes_room=None)
            squeezed = True
        if lay.y > max_height and view.notes:
            # 从末尾截笔记:按超出的高度估一个行数,排一遍还超就再少一行
            total = len(wrap(view.notes, style.px(13), width - 2 * style.px(16)))
            room = total - math.ceil((lay.y - max_height) / style.px(20))
            while True:
                lay = _layout(view, style, width, now, compact=squeezed, notes_room=max(1, room))
                if lay.y <= max_height or room <= 1:
                    break
                room -= 1
        lay.compact_actions = squeezed
    height = max(style.px(MIN_HEIGHT) if not compact else 0, min(lay.y, max_height))
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, width - 1, height - 1), style.px(12), fill=(*BG, round(255 * style.opacity)),
                        outline=(255, 255, 255, 36), width=max(1, style.px(1)))
    _draw(d, lay, style)
    for sp in lay.spinners:
        draw_spinner(img, sp, -90)
    return Rendered(img, lay.spinners, lay.compact_actions, lay.notes_cut)


def _draw(d: ImageDraw.ImageDraw, lay: _Layout, style: Style) -> None:
    s = style.px
    for op in lay.ops:
        kind = op[0]
        if kind == "text":
            _, x, y, t, size, color = op
            d.text((x, y), t, font=_font(size), fill=color)
        elif kind == "rtext":
            _, x, y, t, size, color = op
            d.text((x - _font(size).getlength(t), y), t, font=_font(size), fill=color)
        elif kind == "dot":
            _, x, y, r, color = op
            d.ellipse((x, y, x + r, y + r), fill=color)
        elif kind == "line":
            _, x1, y, x2 = op
            d.line((x1, y, x2, y), fill=(255, 255, 255, 30), width=1)
        elif kind == "mark":
            _, x, cy, state, color = op
            w = max(2, s(2))
            if state == "done":
                d.line((x + s(2), cy, x + s(6), cy + s(4), x + s(13), cy - s(5)), fill=(*color, 255), width=w,
                       joint="curve")
            elif state == "failed":
                d.line((x + s(3), cy - s(5), x + s(12), cy + s(4)), fill=(*color, 255), width=w)
                d.line((x + s(3), cy + s(4), x + s(12), cy - s(5)), fill=(*color, 255), width=w)
            elif state == "skipped":
                d.line((x + s(3), cy, x + s(12), cy), fill=(*TEXT, 110), width=w)
            else:      # pending:三个点
                for k in range(3):
                    cx = x + s(2 + 5 * k)
                    d.ellipse((cx, cy - s(1), cx + s(3), cy + s(2)), fill=(*color, 150))


def draw_spinner(image: Image.Image, sp: Spinner, angle: float) -> None:
    """在 image 上画一帧加载圈(就地修改):先用底色盖掉上一帧,再画淡圆环和转到 angle 的一段弧。"""
    d = ImageDraw.Draw(image)
    box = (sp.x, sp.cy - sp.r, sp.x + 2 * sp.r, sp.cy + sp.r)
    pad = sp.width
    region = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
    under = image.getpixel((min(image.width - 1, region[2] + 1), sp.cy))
    d.rectangle(region, fill=under)
    d.arc(box, 0, 360, fill=(*ACCENT, 60), width=sp.width)
    d.arc(box, angle, angle + 240, fill=(*ACCENT, 255), width=sp.width)


def main() -> None:
    """调试:python -m cwagent.overlay.render <对局目录> <输出.png>,按这局此刻的状态画一张。"""
    from .state import build

    from ..jsonfile import read_dict

    run = Path(sys.argv[1])
    out = render(build(run, read_dict(run / "meta.json"), True), Style(footer="Ctrl+Alt+F10 停止 · Ctrl+Alt+H 切换"))
    out.image.save(sys.argv[2])
    print(f"{out.image.size},操作栏压缩 {out.compact_actions},笔记截掉 {out.notes_cut} 字")


if __name__ == "__main__":
    main()

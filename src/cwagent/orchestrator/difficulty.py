"""标准博弈的难度选择:不靠模型,读界面上当前选中的职级(如 A8-1),按差几层点箭头。

界面(1920x1080 客户区;维护者账号 2026-11-14、11-30 的记录,另有一个最高职级 A5 的账号 12-06 的记录):
列表里选中的一行高亮,它正上方是一条职级标题(如「A8 财富造物主」「A7 资本帝王」),跟着选中行所在的职级组变;
选中行左边六边形里的大数字是组内第几层。全屏识别常漏掉这个大数字,单独截出来、只留接近纯白的笔画再认就稳了。
各职级组层数不同(A8 有 20 层,A8-1 下面紧挨着 A7-9)。列表上下各有一个箭头,点一下换一层(M7A S2 版的做法,
比滚轮可控:滚轮约 3 格才变一层,还会受滚动惯性影响);「返回最高职级」回到账号已解锁的最高一层(已经在最高时不显示);
底部有「开始对局」。比最高职级高的层带锁、「开始对局」变灰,所以目标还没解锁时用最高职级
(和 M7A「晋升点封顶档」没解锁时用已解锁最高难度一样)。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import replace

import numpy as np
from PIL import Image, ImageOps

from ..vision.ocr import Ocr, TextBox, find

UP_ARROW = (0.5, 0.139)     # 列表上方的「∧」:往上一层(敌人难度更高);坐标取自 M7A,2026-11-14 截图核对
DOWN_ARROW = (0.5, 0.782)   # 列表下方的「∨」:往下一层
MAX_MOVES = 20              # 最多调几轮(每轮按差几层连点,再读一次)

HIGHEST = "最高职级"
GROUP_NAMES = ("黑铁", "青铜", "翠钢", "钴银", "冰钛", "紫金", "投资大师", "资本帝王", "财富造物主")   # A0~A8(M7A 的职级名)
Rank = tuple[int, int]      # (职级组, 组内第几层)


def parse_target(target: str) -> Rank | str | None:
    """「A8-1」→ (8, 1);「最高职级」(或 highest)→ HIGHEST;看不懂 → None。"""
    t = target.strip()
    if t in (HIGHEST, "highest"):
        return HIGHEST
    m = re.fullmatch(r"A([0-8])-(\d{1,2})", t.upper())
    return (int(m[1]), int(m[2])) if m and int(m[2]) >= 1 else None


def fmt(rank: Rank) -> str:
    return f"A{rank[0]}-{rank[1]}"


def rank_title(boxes: list[TextBox]) -> tuple[int, float] | None:
    """选中行上方的职级标题:(职级组, 标题的纵坐标)。「A7」读不出时按职级名认。"""
    left = [b for b in boxes if b.x < 0.15 and 0.1 < b.y < 0.75]
    for b in left:
        if m := re.match(r"A([0-8])", b.text):
            return int(m[1]), b.y
    for b in left:
        for group, name in enumerate(GROUP_NAMES):
            if name in b.text:
                return group, b.y
    return None


TITLE_AREA = (0.0, 0.1, 0.25, 0.65)    # 职级标题可能出现的范围(x, y, w, h):跟着选中行上下移
DIGIT_HEIGHT = 64                       # 认层数前把数字缩放到的高度(像素)


def find_title(image: Image.Image, boxes: list[TextBox], ocr: Ocr) -> tuple[int, float] | None:
    """职级标题 (职级组, 纵坐标)。全屏识别有时漏掉它(11 月的记录里约三分之一的难度界面没读到「A?」,
    含列表还在滚的帧),这时单独认左边一条。"""
    title = rank_title(boxes)
    if title is not None:
        return title
    x, y, w, h = TITLE_AREA
    W, H = image.size
    crop = image.convert("RGB").crop((int(x * W), int(y * H), int((x + w) * W), int((y + h) * H)))
    return rank_title([replace(b, x=x + b.x * w, y=y + b.y * h, w=b.w * w, h=b.h * h) for b in ocr(crop)])


def _keep_tall(mask: np.ndarray) -> np.ndarray:
    """按空列把笔画切成几段,只留和最高那段差不多高的:选中行没解锁时数字左边有个锁形图标,只有数字一半高。"""
    cols = np.flatnonzero(mask.any(axis=0))
    if cols.size == 0:
        return mask
    runs = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    heights = []
    for run in runs:
        rows = np.flatnonzero(mask[:, run].any(axis=1))
        heights.append(rows[-1] - rows[0] + 1)
    out = np.zeros_like(mask)
    for run, height in zip(runs, heights):
        if height >= 0.7 * max(heights):
            out[:, run] = mask[:, run]
    return out


def read_layer(image: Image.Image, title_y: float, ocr: Ocr) -> int | None:
    """职级标题下方六边形里的大数字(组内第几层)。全屏识别时这个数字常读不出:背景花纹和六边形边框都不够白,
    只留接近纯白的笔画,裁到笔画范围、缩放到固定高度、四周留同样宽的白边,涂成白底黑字再认
    (单独一个细「1」留白不够时会漏;2026-11-14、11-30 等 40 帧停稳的截图这样认全对)。"""
    im = image.convert("RGB")
    w, h = im.size
    crop = im.crop((int(0.09 * w), int((title_y + 0.035) * h), int(0.205 * w), int((title_y + 0.175) * h)))
    white = _keep_tall(np.asarray(crop).min(axis=2) > 225)
    if not white.any():
        return None
    rows, cols = np.flatnonzero(white.any(axis=1)), np.flatnonzero(white.any(axis=0))
    glyph = Image.fromarray(np.where(white[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1], 0, 255).astype(np.uint8))
    glyph = glyph.resize((max(1, round(glyph.width * DIGIT_HEIGHT / glyph.height)), DIGIT_HEIGHT))
    boxes = ocr(ImageOps.expand(glyph, border=DIGIT_HEIGHT, fill=255).convert("RGB"))
    digits = "".join(b.text for b in sorted(boxes, key=lambda b: b.x) if re.fullmatch(r"\d+", b.text))
    return int(digits) if digits and 1 <= int(digits) <= 30 else None


def read_rank(image: Image.Image, boxes: list[TextBox], ocr: Ocr) -> Rank | None:
    """当前选中的职级 (组, 层);读不出返回 None。"""
    title = find_title(image, boxes, ocr)
    if title is None:
        return None
    layer = read_layer(image, title[1], ocr)
    return (title[0], layer) if layer else None


def select(device, ocr: Ocr, target: str, log: Callable[[str], None], sleep=time.sleep,
           read: Callable[[Image.Image, list[TextBox], Ocr], Rank | None] = read_rank) -> str | None:
    """调到目标难度,返回实际选中的难度(如「A8-1」),之后由调用方点「开始对局」;读不出、调不到返回 None,交给模型。
    目标是「最高职级」或还没解锁(比最高职级高)时,用账号的最高职级。"""
    want = parse_target(target)
    if want is None:
        log(f"难度:看不懂目标难度 {target}(应为 A8-1 这样的职级加层数,或「{HIGHEST}」)")
        return None

    def look() -> tuple[list[TextBox], Rank | None]:
        for attempt in range(2):     # 读不出就再截一次(列表可能还在滚)
            if attempt:
                sleep(0.3)
            image = device.grab().image
            boxes = ocr(image)
            rank = read(image, boxes, ocr)
            if rank is not None:
                break
        return boxes, rank

    boxes, rank = look()
    top = find(boxes, "^返回最高职级$")
    if top is not None:
        device.click(top.x, top.y)
        sleep(1.0)
        boxes, rank = look()
    if rank is None:
        log("难度:读不出当前选中的职级")
        return None
    if want == HIGHEST:
        log(f"难度:最高职级 {fmt(rank)}")
        return fmt(rank)
    if want > rank:
        log(f"难度:{target} 还没解锁,用最高职级 {fmt(rank)}")
        return fmt(rank)
    seen, stuck = {rank}, 0
    for _ in range(MAX_MOVES):
        if rank == want:
            log(f"难度:{fmt(rank)}")
            return fmt(rank)
        if rank[0] == want[0]:
            clicks = rank[1] - want[1]     # 同一组:差几层点几下(负数往上)
        elif rank > want:
            clicks = rank[1]               # 往下跨组:点到下一组的最高层
        else:
            clicks = -1                    # 连点过了头、掉进下一组:一层一层往回
        for _ in range(abs(clicks)):
            device.click(*(DOWN_ARROW if clicks > 0 else UP_ARROW))
            sleep(0.25)
        sleep(0.4)
        before = rank
        _, rank = look()
        if rank is None:
            log("难度:调的时候读不出当前选中的职级")
            return None
        if rank == before:               # 点击被吞了:同样再点一轮,还不动才放弃(到了列表尽头)
            stuck += 1
            if stuck >= 2:
                log(f"难度:调不到 {target}(点箭头后一直停在 {fmt(rank)})")
                return None
            continue
        if rank in seen:                 # 来回跳:这一组没有目标那么多层
            log(f"难度:调不到 {target}(停在 {fmt(rank)},可能没有这一层)")
            return None
        seen.add(rank)
        stuck = 0
    if rank == want:
        log(f"难度:{fmt(rank)}")
        return fmt(rank)
    log(f"难度:调了 {MAX_MOVES} 轮还没到 {target}(现在 {fmt(rank)})")
    return None

"""程序直接执行的固定流程(不经过模型):收集本位面的节点序列、打开晶矿。

晶矿的检测和时机参考 March7thAssistant(GPL-3.0)S2 版的 _gather / reward_orbs:霍夫圆找出每个晶矿球,
每个备战回合一开始先开、出战前再看一次,失败只放过当前节点。开法优先用虚拟手柄(LT+RT 一次全开,
device/gamepad.py),手柄用不了时像 M7A 那样用鼠标逐个横向划过。

都只在备战界面、商店收起时执行,每一步都截图确认效果,不对就放弃,交回模型。
坐标以 1920x1080 客户区实测(2026-11-14)。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from ..device import UserInterrupt
from ..knowledge.affixes import clean_desc, valid_name
from ..vision.ocr import Ocr, TextBox, find, has
from ..vision.shop import shop_state

TOP_FIRST_NODE = (0.307, 0.058)     # 备战界面顶部节点轨道的第一个图标
PLANE_WAIT = 4.0                    # 点开后最多等多久「位面详情」出来(节点图标可能还在播「获得经验」动画)
DETAIL_ROW = (0.48, 0.61)           # 位面详情里中间那一排节点图标的纵向范围
DETAIL_PANEL = (0.0, 0.60, 1.0, 0.25)
CLOSE_X = (0.969, 0.063)
ORB_SEARCH = (1275, 202, 1624, 465)   # 找晶矿球的范围(像素,x0, y0, x1, y1):避开上方道具栏(M7A)
GIFT_SEARCH = (1280, 112, 1570, 270)  # 奇遇倒计时礼盒可能出现的范围
GIFT_TEMPLATE = Path(__file__).resolve().parents[1] / "assets" / "crystals" / "timed_gift.png"   # 取自 M7A
BENCH_FULL_AREA = (0.2, 0.22, 0.6, 0.12)   # 「备战席已满」提示
AFFIX_ROW = (0.40, 0.89, 0.58, 0.06)  # 位面详情底部的敌人词条(在「敌人难度」右边;2026-11-14 截图:y 0.92,x 0.45~0.73)
AFFIX_BLANK = (0.12, 0.45)            # 位面详情左边的空白:点它收起词条说明【待核实】


def _arr(image: Image.Image) -> np.ndarray:
    im = image.convert("RGB")
    if im.size != (1920, 1080):
        im = im.resize((1920, 1080))
    return np.asarray(im)


# ---------------------------------------------------------------- 位面节点序列

def detail_nodes(image: Image.Image) -> list[float]:
    """位面详情界面中间一排节点图标的横坐标(从左到右)。"""
    a = _arr(image)
    y0, y1 = int(DETAIL_ROW[0] * 1080), int(DETAIL_ROW[1] * 1080)
    gray = cv2.cvtColor(a[y0:y1], cv2.COLOR_RGB2GRAY)
    circles = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=60, param1=120, param2=30,
                               minRadius=18, maxRadius=40)
    if circles is None:
        return []
    cs = circles[0]
    row = float(np.median(cs[:, 1]))          # 节点都在同一条线上,偏离这一行的是别的圆形图案
    return sorted(round(float(c[0]) / 1920, 3) for c in cs if abs(float(c[1]) - row) <= 10)


def _panel_text(boxes: list[TextBox]) -> str:
    x, y, w, h = DETAIL_PANEL
    inside = [b for b in boxes if x <= b.x <= x + w and y <= b.y <= y + h and not b.text.startswith("UID")]
    inside.sort(key=lambda b: (round(b.y, 2), b.x))
    return " ".join(b.text for b in inside)


def affix_tooltip(boxes: list[TextBox], affix: TextBox) -> str:
    """点开词条后它正上方弹出的说明小框:第一行是词条名,下面左对齐的几行是说明(2026-11-17 实机截图)。
    只取这个框里的字;位面详情里上一次点开的节点说明还开着,不能把新出现的字都当说明。"""
    title = next((t for t in boxes if t.text == affix.text and affix.y - 0.12 < t.y < affix.y - 0.03), None)
    if title is None:
        return ""
    left = title.x - title.w / 2
    lines = [t for t in boxes if title.y < t.y < affix.y - 0.02 and abs((t.x - t.w / 2) - left) < 0.015]
    return "".join(t.text for t in sorted(lines, key=lambda t: t.y))


def read_affixes(device, ocr: Ocr, boxes: list[TextBox], book, log: Callable[[str], None],
                 debug: Path | None = None) -> list[tuple[str, str]]:
    """位面详情底部的敌人词条:[(名字, 说明)]。词条库里有说明的直接用;没有的点开读,说明存进词条库(维护者:官方接口
    没有词条数据,边点边存)。点开后界面上新出现的文字就是说明;每张说明截一张图到 debug 里,方便核对。"""
    x, y, w, h = AFFIX_ROW
    row = sorted((b for b in boxes if x <= b.x <= x + w and y <= b.y <= y + h and not b.text.startswith("敌人难度")
                  and valid_name(b.text) and not b.text[0].isdigit()), key=lambda b: b.x)
    out: list[tuple[str, str]] = []
    for b in row:
        desc = book.get(b.text) if book is not None else ""
        if not desc and book is not None:
            before = {t.text for t in boxes}
            device.click(b.x, b.y)
            time.sleep(0.8)
            shot = device.grab()
            now = ocr(shot.image)
            desc = affix_tooltip(now, b) or "".join(
                t.text for t in sorted((t for t in now if t.text not in before and not (y <= t.y <= y + h)),
                                       key=lambda t: (round(t.y, 2), t.x)))
            if debug is not None:
                debug.mkdir(parents=True, exist_ok=True)
                shot.image.convert("RGB").save(debug / f"{time.strftime('%H%M%S')}-词条-{b.text}.jpg", quality=80)
            device.click(*AFFIX_BLANK)
            time.sleep(0.6)
            boxes = ocr(device.grab().image)
            desc = clean_desc(desc)
            if desc:
                book.record(b.text, desc)
            if not has(boxes, "位面详情"):
                log("读敌人词条:收起说明后不在位面详情了,剩下的词条不读")
                out.append((b.text, desc))
                break
        out.append((b.text, desc))
    return out


def open_plane_detail(device, ocr: Ocr, log: Callable[[str], None], *, wait: float = PLANE_WAIT):
    """点顶部第一个节点图标打开「位面详情」,返回 (画面, 界面文字);打不开返回 None。

    刚打完后节点图标还在播「获得经验」之类的动画,这时候点会被吞(2026-11-16 实机,1-2 那一次就是这样
    白丢了一个位面的词条)。所以点完不是等一下再看一眼,而是轮询等它出来;等不到再点一次,两次都不行才放弃。
    维护者建议:与其失败了下个回合重试,不如一开始就把等待放长。

    商店展开时顶部第一个节点的位置正好是商店第 1 张角色卡,点了就买下(2026-12-21 实机):点之前、等的时候
    看到商店开着就不点了,返回 None,由调用方收起商店后下个回合再试。
    """
    for _ in range(2):
        frame = device.grab()                     # 点击之前先看一眼:已经开着就别再点,免得把它关掉
        boxes = ocr(frame.image)
        if has(boxes, "位面详情"):
            return frame, boxes
        if shop_state(boxes):
            log("收集节点:商店展开着,先不点顶部节点(会点到商店第 1 格)")
            return None
        device.click(*TOP_FIRST_NODE)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(0.2)
            frame = device.grab()
            boxes = ocr(frame.image)
            if has(boxes, "位面详情"):
                return frame, boxes
            if shop_state(boxes):
                log("收集节点:点顶部节点时商店自己展开了,可能点到了商店第 1 格,不再点")
                return None
    log("收集节点:等了两个来回也没打开位面详情,放弃")
    return None


CLOSE_TRIES = 6
NODE_POLL = 0.25        # 点节点后每隔多久看一眼说明换了没有
NODE_WAIT = 1.8         # 说明最多等多久换成新节点(原来固定等 0.6 秒,没换就当重复丢掉)
NODE_ID = re.compile(r"([1-3])-(\d{1,2})(?=\s)")
NODE_NEAR = 0.02        # 两次找到的节点图标横坐标差这么多以内算同一个


def node_line(text: str) -> tuple[int, str] | None:
    """位面详情的说明 → (节点在本位面的序号, 从节点号开始的说明)。节点号前面常多读出图标的字
    (实机读到过「■ 3-7」「电 1-6」),从节点号截起;前面多出来的字超过几个就不算节点说明。"""
    m = NODE_ID.search(text)
    if m is None or m.start() > 4:
        return None
    return int(m.group(2)), text[m.start():].strip()


def _read_node(device, ocr: Ocr, x: float, y: float, seen: Collection[int],
               before: str) -> tuple[tuple[int, str] | None, list[TextBox]]:
    """点一个节点图标,等说明换成还没读过的节点再读(说明有时过一会儿才刷新,早读会读到上一个节点)。
    before 是点之前的说明:刚打开位面详情时可能已经写着某个节点,没变就不算这次点出来的。
    等不到就返回最后一眼读到的(可能是读过的,也可能正是点之前就显示着的那个节点)。"""
    device.click(x, y)
    deadline = time.monotonic() + NODE_WAIT
    while True:
        time.sleep(NODE_POLL)
        boxes = ocr(device.grab().image)
        text = _panel_text(boxes)
        got = node_line(text)
        if (got is not None and got[0] not in seen and text != before) or time.monotonic() >= deadline:
            return got, boxes


def _gap_xs(found: dict[int, float], xs: list[float]) -> dict[int, float]:
    """读到的节点里序号有缺口时,缺的那几个该点哪里:{序号: 横坐标}。
    两边的节点都读到了才补;中间有这一轮新找到、还没对上序号的图标就用它,没有就按两边等距插值。"""
    out: dict[int, float] = {}
    if not found:
        return out
    known = sorted(found)
    for k in range(1, known[-1]):
        if k in found:
            continue
        left = max((i for i in known if i < k), default=None)
        right = min(i for i in known if i > k)
        if left is None:
            continue
        lo, hi = found[left], found[right]
        between = [x for x in xs if lo + NODE_NEAR < x < hi - NODE_NEAR
                   and all(abs(x - v) > NODE_NEAR for v in found.values())]
        guess = lo + (hi - lo) * (k - left) / (right - left)
        out[k] = min(between, key=lambda x: abs(x - guess)) if between else guess
    return out


def survey_plane(device, ocr: Ocr, log: Callable[[str], None], *, affixes: list | None = None, book=None,
                 debug: Path | None = None) -> list[str] | None:
    """打开位面详情,逐个点节点读说明(传了 affixes 时再读底部的敌人词条,放进这个列表),关闭后回到备战界面。
    说明按节点号排好返回;失败返回 None。

    节点会漏:霍夫圆偶尔少找一个图标,说明也偶尔过一会儿才刷新(实机三次:漏 1-7、漏 1-9、漏 3-2,
    漏了 3-2 时 3-1 被当成最后一个节点)。所以点完一轮按节点号查缺口,换一帧重新找图标,
    缺口两边都读到了就点中间补读;还缺就存一张位面详情的图到 debug。"""
    opened = open_plane_detail(device, ocr, log)
    if opened is None:
        return None
    frame, boxes = opened
    y = (DETAIL_ROW[0] + DETAIL_ROW[1]) / 2 - 0.003
    texts: dict[int, str] = {}
    found: dict[int, float] = {}

    def read(x: float) -> None:
        nonlocal boxes
        got, boxes = _read_node(device, ocr, x, y, texts, _panel_text(boxes))
        if got is not None and got[0] not in texts:
            texts[got[0]] = got[1]
            found[got[0]] = x

    for x in detail_nodes(frame.image):
        read(x)
    shot = device.grab()
    xs = detail_nodes(shot.image)
    for x in xs:       # 第一眼时图标可能还在播动画:换一帧再找,有没点过的图标就补点
        if all(abs(x - v) > NODE_NEAR for v in found.values()):
            read(x)
    for x in _gap_xs(found, xs).values():
        read(x)
    missing = [k for k in range(1, max(texts, default=0)) if k not in texts]
    if missing:
        log(f"收集节点:还缺第 {'、'.join(map(str, missing))} 个节点的说明")
        if debug is not None:
            try:
                debug.mkdir(parents=True, exist_ok=True)
                shot.image.convert("RGB").save(debug / f"{time.strftime('%H%M%S')}-位面详情-缺节点.jpg", quality=80)
            except Exception:  # noqa: BLE001 - 存图失败不影响收集
                pass
    lines = [texts[k] for k in sorted(texts)]
    if affixes is not None:
        try:
            # 底部的词条一直在,用最后一个节点那一眼的文字就行(原来再截一张、整屏再识别一次)
            affixes.extend(read_affixes(device, ocr, boxes, book, log, debug))
        except UserInterrupt:
            raise
        except Exception as e:  # noqa: BLE001 - 词条读不出不影响收集节点
            log(f"读敌人词条出错:{type(e).__name__}: {e}")
    device.click(*CLOSE_X)
    for _ in range(CLOSE_TRIES):          # 回到备战界面就走(原来固定等 1 秒)
        time.sleep(0.25)
        if find(ocr(device.grab().image), "备战阶段"):
            return lines
    log("收集节点:关闭位面详情后没回到备战界面")
    return lines


# ---------------------------------------------------------------- 奇遇伙伴

COMPANION_ICON = (0.039, 0.123)          # 备战界面左上角的奇遇伙伴头像(2026-11-16 实机)
COMPANION_BUBBLE = (0.28, 0.75, 0.55, 0.18)   # 详情页里悬停头像后弹出的气泡(名字 + 它带来什么)
COMPANION_FIRST_X = 0.263                # 左下角第一个伙伴头像的 x(1920x1080 实测)
COMPANION_STEP = 0.077                   # 头像间距,按它往右一个个试
COMPANION_Y = 0.863                      # 头像的 y(悬停位置)
COMPANION_SLOTS = 6                      # 最多试几个
COMPANION_CLOSE = (0.970, 0.060)         # 详情页右上角的 X


def _bubble(ocr: Ocr, image: Image.Image) -> str:
    # 气泡区域右边会蹭到头像下面那块名字标签的残字(实机读到过末尾多一个「狼」),单字丢掉
    rows = sorted((b for b in ocr(image, COMPANION_BUBBLE) if len(b.text) > 1), key=lambda b: (round(b.y, 2), b.x))
    return " ".join(b.text for b in rows)


def companion_of_bubble(text: str, known=()) -> tuple[str, str]:
    """气泡文字 → (伙伴名, 效果原文)。

    实机见过的写法:「不死狼将在【幕后茶歇】找你聊聊新的委托。」(名字在句首)、
    「你会在幕后茶歇遇到三月兔。」(名字在「遇到」后面)、「汪汪丹想要保护你！ 本局奇遇：？？？」(2026-11-17,
    效果还没揭晓)。先找已知的伙伴名(开局界面读到的、档案里有的),再按句式抽;都抽不到就返回 ("", 全文)。
    """
    for name in sorted({n for n in known if n}, key=len, reverse=True):
        if name in text:
            return name, text
    m = re.match(r"^([\u4e00-\u9fffA-Za-z0-9·★]{2,10}?)(?:将在|会|找你|想要|想|要|正在|已经|来)", text)
    if m:
        return m.group(1), text
    m = re.search(r"(?:遇到|遇见|碰上)([\u4e00-\u9fffA-Za-z0-9·★]{2,10})[。,，]", text)
    return (m.group(1), text) if m else ("", text)


def read_companions(device, ocr: Ocr, log: Callable[[str], None], debug: Path | None = None) -> list[str] | None:
    """点备战界面左上角的奇遇伙伴头像,在「主角光环与奇遇详情」页面左下角逐个悬停,读出本局的奇遇伙伴。

    奇遇伙伴的出场时机不定(维护者 2026-11-16);这一页左下角列着本局所有的伙伴,鼠标停在头像上会弹气泡,
    写着它是谁、带来什么,例如「不死狼将在【幕后茶歇】找你聊聊新的委托。/ 第一位面的最后的奖励节点将替换为幕后茶歇。」
    (2026-11-16 实机截图)。读完点右上角 X 回备战界面。打不开或读不到就返回 None,不影响备战。
    """
    device.click(*COMPANION_ICON)
    time.sleep(1.2)
    if not has(ocr(device.grab().image), "主角光环与奇遇详情"):
        log("读奇遇伙伴:没有打开详情页,放弃")
        return None
    lines: list[str] = []
    seen_norm: set[str] = set()
    misses = 0
    for i in range(COMPANION_SLOTS):
        device.move(COMPANION_FIRST_X + i * COMPANION_STEP, COMPANION_Y)
        time.sleep(0.7)
        shot = device.grab()
        text = _bubble(ocr, shot.image)
        norm = re.sub(r"[\s:：,，.。]+", "", text) if text else ""
        if text and norm not in seen_norm and debug is not None:   # 每个伙伴的气泡存一张,核对读得对不对
            debug.mkdir(parents=True, exist_ok=True)
            shot.image.convert("RGB").save(debug / f"{time.strftime('%H%M%S')}-奇遇伙伴-{len(lines) + 1}.jpg", quality=80)
        if not text or norm in seen_norm:
            misses += 1
            if misses >= 2:      # 连续两个位置读不到就认为没有更多伙伴
                break
            continue
        misses = 0
        seen_norm.add(norm)
        lines.append(text)
    device.click(*COMPANION_CLOSE)
    time.sleep(0.8)
    if not find(ocr(device.grab().image), "备战阶段"):
        log("读奇遇伙伴:关掉详情页后没回到备战界面")
    return lines


# ---------------------------------------------------------------- 晶矿

_GIFT: np.ndarray | None = None


def _gift(gray: np.ndarray) -> tuple[int, int] | None:
    """奇遇的倒计时礼盒(会在面板上停留好几个回合)的中心。"""
    global _GIFT
    if _GIFT is None:
        _GIFT = cv2.cvtColor(np.asarray(Image.open(GIFT_TEMPLATE).convert("RGB")), cv2.COLOR_RGB2GRAY)
    x0, y0, x1, y1 = GIFT_SEARCH
    scores = cv2.matchTemplate(gray[y0:y1, x0:x1], _GIFT, cv2.TM_CCOEFF_NORMED)
    _, best, _, (x, y) = cv2.minMaxLoc(scores)
    return (x0 + x + _GIFT.shape[1] // 2, y0 + y + _GIFT.shape[0] // 2) if best >= 0.86 else None


def find_orbs(image: Image.Image) -> list[tuple[int, int, int]]:
    """面板里的晶矿球(像素坐标 x, y, 半径)。商店收起时才准(商店卡片会被认成很多圆)。

    做法取自 M7A 的 reward_orbs:霍夫圆检测,避开上方道具栏,奇遇的倒计时礼盒不算。另外按圆心颜色核对
    (晶矿是蓝、灰白、金色的亮球),筛掉浮窗文字等形成的圆,并去掉重叠的重复圆。
    实测(2026-11-15,第一、二位面 20 多张截图):空面板全是 0,有晶矿时都能检出;刚掉落还在放特效时会多数。"""
    a = _arr(image)
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    hsv = cv2.cvtColor(a, cv2.COLOR_RGB2HSV)
    x0, y0, x1, y1 = ORB_SEARCH
    circles = cv2.HoughCircles(cv2.medianBlur(gray[y0:y1, x0:x1], 5), cv2.HOUGH_GRADIENT, 1.1, 22,
                               param1=85, param2=17, minRadius=12, maxRadius=37)
    if circles is None:
        return []
    gift = _gift(gray)
    orbs: list[tuple[int, int, int]] = []
    for cx, cy, cr in circles[0]:
        x, y, r = x0 + int(cx), y0 + int(cy), int(cr)
        if gift and gift[0] - 83 <= x <= gift[0] + 83 and gift[1] - 51 <= y <= gift[1] + 112:
            continue
        k = max(4, int(r * 0.55))
        h, s, v = np.median(hsv[y - k:y + k, x - k:x + k].reshape(-1, 3), axis=0)
        blue = 95 <= h <= 125 and s >= 90 and v >= 150
        grey = s <= 70 and v >= 140
        gold = 15 <= h <= 35 and s >= 100 and v >= 170
        if not (blue or grey or gold):
            continue
        if any((x - ox) ** 2 + (y - oy) ** 2 < (0.75 * max(r, orr)) ** 2 for ox, oy, orr in orbs):
            continue
        orbs.append((x, y, r))
    return orbs


def settled_orbs(device, image: Image.Image, *, seconds: float = 4.0) -> tuple[Image.Image, int]:
    """等晶矿个数稳定(刚掉落时有特效,个数会跳),返回最后一张截图和个数。"""
    count = len(find_orbs(image))
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(ORB_POLL)
        image = device.grab().image
        now = len(find_orbs(image))
        if now == count:
            break
        count = now
    return image, count


def bench_full(boxes: list[TextBox]) -> bool:
    """界面中间「备战席已满」的提示:晶矿里的角色放不下。"""
    return find(boxes, "备战席已满", region=BENCH_FULL_AREA) is not None


@dataclass
class Crystals:
    before: int
    after: int
    how: str
    full: bool = False    # 备战席满了,晶矿里的角色放不下

    @property
    def opened(self) -> bool:
        return self.after < self.before

    def text(self) -> str:
        if self.after == 0:
            return f"划开晶矿({self.before} 个)"
        if self.full:
            done = f"划开 {self.before - self.after} 个晶矿," if self.opened else "晶矿没开成:"
            return f"{done}还剩 {self.after} 个,备战席满了,晶矿里的角色放不下"
        return f"划开 {self.before - self.after} 个晶矿,还剩 {self.after} 个" if self.opened else "尝试划开晶矿(没变化)"


PROMPT_AREA = (0.62, 0.08, 0.3, 0.42)   # 手柄界面里晶矿上的「开启 LT + RT」提示
ORB_POLL = 0.3          # 数晶矿的间隔(找圆只要几毫秒;原来 0.7 秒)
PAD_TRIES = 6           # 切到手柄界面后最多看几眼「开启」提示(原来固定等 1 秒再看一眼)
OPEN_TRIES = 8          # 按了 LT+RT 后最多看几眼晶矿消失(原来固定等 1.5 秒)
SHOP_OPEN = (0.8, 0.85, 0.1, 0.12)      # 商店展开时右下角是「收起」


def _save(debug: Path | None, name: str, image: Image.Image) -> None:
    if debug is not None:
        debug.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(debug / f"{time.strftime('%H%M%S')}-{name}.jpg", quality=80)


def _by_pad(device, ocr: Ocr | None, log: Callable[[str], None], debug: Path | None) -> bool:
    """手柄 LT+RT 一次全开。切到手柄界面后看不到「开启」提示就不按,返回 False。"""
    enter = getattr(device, "pad_enter", None)
    if enter is None or not enter():
        error = getattr(getattr(device, "pad", None), "error", "")
        if error:
            log(f"晶矿:{error},改用鼠标")
        return False
    shot = device.grab().image
    boxes = []
    if ocr is not None:
        for i in range(PAD_TRIES):        # 「开启」提示出来(或者商店自己展开了)就不再等
            if i:
                time.sleep(0.15)
                shot = device.grab().image
            boxes = ocr(shot)
            if find(boxes, "^开启$", region=PROMPT_AREA) or find(boxes, "^收起$", region=SHOP_OPEN):
                break
    _save(debug, "晶矿-手柄界面", shot)
    if ocr is not None:
        if not find(boxes, "^开启$", region=PROMPT_AREA) and find(boxes, "^收起$", region=SHOP_OPEN):
            # 切到手柄界面时商店有时会自己展开(2026-11-14 实机,1-2、1-8 各一次),按 B 收起
            device.pad_press("B")
            shot = device.grab().image
            _save(debug, "晶矿-手柄收起商店", shot)
            boxes = ocr(shot)
        if not find(boxes, "^开启$", region=PROMPT_AREA):
            # 被弹窗挡住时按 LT+RT 会被别的界面吞掉,甚至触发别的操作。不按,改用鼠标
            log("晶矿:手柄界面里没看到「开启」提示,改用鼠标")
            device.pad_exit()
            return False
    device.pad_press_triggers()
    shot = device.grab().image
    for _ in range(OPEN_TRIES):           # 晶矿开完(面板上找不到了)就切回键鼠
        if not find_orbs(shot):
            break
        time.sleep(0.15)
        shot = device.grab().image
    _save(debug, "晶矿-按了LT+RT", shot)
    device.pad_exit()
    return True


def _by_mouse(device, count: int) -> None:
    """鼠标逐个横向划过晶矿(M7A 的 _gather):晶矿会漂移,每次都按最新位置划。连续两次个数没减少就停。"""
    misses = 0
    for _ in range(count + 2):
        orbs = find_orbs(device.grab().image)
        if not orbs:
            return
        x, y, _ = orbs[0]
        device.drag(max(1275, x - 86) / 1920, y / 1080, min(1638, x + 88) / 1920, y / 1080, duration=0.5)
        time.sleep(0.8)
        now = len(find_orbs(device.grab().image))
        misses = misses + 1 if now >= len(orbs) else 0
        if misses >= 2:
            return


def open_crystals(device, image: Image.Image, log: Callable[[str], None], *, ocr: Ocr | None = None,
                  debug: Path | None = None) -> Crystals | None:
    """打开晶矿(调用前确保备战界面、商店收起、没有弹窗)。没有晶矿返回 None。

    先用手柄 LT+RT 一次全开(2026-11-14 实机验证);手柄用不了或没看到「开启」提示时,改用鼠标逐个划。
    晶矿里有角色而备战席满了时开不了(界面中间提示「备战席已满」),交给模型腾位置。每一步截图存到 debug 目录。"""
    if not find_orbs(image):
        return None
    image, before = settled_orbs(device, image)
    if not before:
        return None
    _save(debug, "晶矿-开之前", image)
    how = "手柄" if _by_pad(device, ocr, log, debug) else "鼠标"
    if how == "鼠标":
        _by_mouse(device, before)
    after_image, after = settled_orbs(device, device.grab().image, seconds=2.5)
    _save(debug, "晶矿-开之后", after_image)
    full = bool(after) and ocr is not None and bench_full(ocr(after_image))
    result = Crystals(before, after, how, full)
    log(f"晶矿({how}):开之前 {before} 个,开之后 {after} 个" + (",备战席已满" if full else ""))
    return result


# ---------------------------------------------------------------- 节点结算页的小队生命明细

# 节点结算页「小队生命值 N」右边有个「i」,点开是「小队生命值结算说明」:逐行列出这一场小队生命的增减,
# 如「基础伤害 -10 / 未完成进度伤害 -8 / 长线作战 +2」,触发保险时多一行「保险机制 +N」;行数不固定
# (维护者 2026-12-06)。弹窗以「i」为锚点、以标题居中;名目左对齐,数字右对齐,扣的是红字、加的是绿字。
# 坐标按 2026-12-06 实机 2-1 结算页(1920x1080):文字框右缘 0.431,「i」在 (0.445, 0.466);
# 标题中心 x 0.592,名目左缘 0.481,数字右缘 0.702,行距 0.032;点左侧空白 (0.2, 0.3) 关掉弹窗。
HP_DETAIL_TITLE = "小队生命值结算说明"
HP_INFO_GAP = 0.015                  # 「i」在「小队生命值 N」文字框右缘再往右多少
HP_INFO_DEFAULT = (0.445, 0.466)     # 文字框没认出时按实测位置点
HP_DETAIL_CLOSE = (0.2, 0.3)         # 结算页左侧空白
HP_ROW_HALF = 0.015                  # 每行数字的裁剪半高
HP_VALUE_WIDTH = 0.06                # 数字那一列往左裁多宽
HP_ROW_GAP = 0.05                    # 行距超过这个就不是同一个弹窗里的行了
_CJK = re.compile(r"[一-鿿]")
_MINUS = "-−—一－"


@dataclass
class HpChange:
    name: str                 # 名目,如「基础伤害」「保险机制」
    delta: int | None         # 增减(扣是负数);没读出是 None
    raw: str = ""             # 数字那一格识别出的原文

    def text(self) -> str:
        return f"{self.name} {self.delta:+d}" if self.delta is not None else f"{self.name} 数值没读出"


def hp_info_button(boxes: list[TextBox]) -> tuple[float, float]:
    """「小队生命值 N」右边那个「i」的位置。文字和数字有时被识别成两个框,这时以数字框的右缘为准。"""
    for b in boxes:
        if re.fullmatch(r"小队生命值\s*\d{1,3}", b.text.strip()):
            return float(b.x + b.w / 2 + HP_INFO_GAP), float(b.y)
    label = find(boxes, "^小队生命值$")
    if label is not None:
        right = [d for d in boxes if re.fullmatch(r"\d{1,3}", d.text.strip())
                 and abs(d.y - label.y) < 0.02 and 0 < d.x - label.x < 0.12]
        if right:
            d = min(right, key=lambda d: d.x - label.x)
            return float(d.x + d.w / 2 + HP_INFO_GAP), float(d.y)
    return HP_INFO_DEFAULT


def _sign(cell: Image.Image) -> int:
    """数字的颜色:红字(扣)返回 -1,绿字(加)返回 1,看不出返回 0。"""
    a = np.asarray(cell.convert("RGB")).astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    red = int(((r > 150) & (r - g > 60) & (r - b > 60)).sum())
    green = int(((g > 150) & (g - r > 40) & (g - b > 20)).sum())
    if max(red, green) < 10:
        return 0
    return -1 if red > green else 1


def _delta(raw: str, sign: int) -> int | None:
    m = re.search(r"\d+", raw)
    if m is None:
        return None
    n = int(m.group(0))
    if sign:
        return sign * n
    head = raw[:m.start()].strip()
    if head and head[-1] in _MINUS:
        return -n
    if head.endswith("+"):
        return n
    return None


def hp_detail(image: Image.Image, boxes: list[TextBox], ocr: Ocr) -> list[HpChange] | None:
    """读开着的「小队生命值结算说明」弹窗;没有这个弹窗返回 None。

    名目用整屏识别的结果(读得准);数字那一列整屏识别常把上下两行并成一个框、丢掉负号(2026-12-06:「-8」「+2」
    读成了「82」),所以逐行裁出数字单独识别,正负看颜色。弹窗后面半透明地透出「数据统计」等文字,
    只认和第一行左缘对齐的名目。数字右缘 = 2 × 标题中心 − 名目左缘(弹窗以标题居中,左右边距相同)。"""
    title = find(boxes, HP_DETAIL_TITLE)
    if title is None:
        return None
    cands = sorted((b for b in boxes if b is not title and b.y > title.y + 0.015 and _CJK.search(b.text)
                    and title.x - 0.20 <= b.x - b.w / 2 <= title.x - 0.05), key=lambda b: b.y)
    if not cands:
        return []
    left = cands[0].x - cands[0].w / 2
    rows: list[TextBox] = []
    for b in cands:
        if abs(b.x - b.w / 2 - left) > 0.012:
            continue
        if rows and b.y - rows[-1].y > HP_ROW_GAP:
            break
        if rows and b.y - rows[-1].y < 0.012:     # 同一行被拆成两个框
            continue
        rows.append(b)
    right = 2 * title.x - left
    W, H = image.size
    out = []
    for b in rows:
        x0 = max(right - HP_VALUE_WIDTH, b.x + b.w / 2 + 0.005)
        cell = image.crop((round(x0 * W), round((b.y - HP_ROW_HALF) * H),
                           round((right + 0.008) * W), round((b.y + HP_ROW_HALF) * H)))
        raw = ocr.line(cell, min_score=0.5)
        name = re.sub(rf"[\s+{re.escape(_MINUS)}]*\d+$", "", b.text).strip()
        out.append(HpChange(name, _delta(raw, _sign(cell)), raw))
    return out


def read_hp_detail(device, ocr: Ocr, log: Callable[[str], None], boxes: list[TextBox],
                   debug: Path | None = None) -> list[HpChange] | None:
    """在节点结算页点开「小队生命值」右边的「i」,读出明细再点空白关掉。打不开返回 None。"""
    device.click(*hp_info_button(boxes))
    shot, rows = None, None
    for wait in (0.6, 0.8):
        time.sleep(wait)
        shot = device.grab()
        rows = hp_detail(shot.image, ocr(shot.image), ocr)
        if rows is not None:
            break
    device.click(*HP_DETAIL_CLOSE)
    time.sleep(0.5)
    if rows is None:
        log("读小队生命明细:没有打开结算说明")
    if shot is not None and (not rows or any(r.delta is None for r in rows) or any("保险" in r.name for r in rows)):
        _save(debug, "小队生命明细", shot.image)      # 没读全的、触发保险的留一张图核对
    return rows


# ---------------------------------------------------------------- 节点结算页的伤害统计

# 节点结算页右边「数据统计」栏只列前三名;点标题右边的放大镜打开「数据统计」面板,列出这一场上场每个人的伤害
# (头像一排,数字在柱子上方,「6910.6万」「0」)。右上角 X 关掉。坐标按 2026-12-06 实机 2-2 结算页(1920x1080):
# 栏标题中心 x 0.609、放大镜 (0.718, 0.527);面板里头像卡 y 697~792 像素,底部彩色色条在 y 788~791,卡宽约 82 像素;
# 数字在 y 0.30~0.62(柱子越高数字越靠上);X 在 (0.780, 0.252)。
# 羁绊也会造成伤害(仙舟舰队的星槎等),列表里会出现羁绊格(2026-12-06 维护者,当天那局 1-5~1-7 实机):深灰方块里一个菱形图标,
# 菱形按档位上色(见过古铜、银色),中间是白色的羁绊图案;底下没有色条。面板按伤害从高到低排,羁绊格可能在任何位置,
# 1-7 那场仙舟舰队 3469.2万排第一。
DAMAGE_BUTTON_DX = 0.109                      # 放大镜在「数据统计」标题框中心右边多少
DAMAGE_BUTTON_DEFAULT = (0.718, 0.527)
DAMAGE_PANEL_TITLE = (0.15, 0.20, 0.25, 0.10)  # 打开后面板左上角的标题「数据统计」
DAMAGE_CLOSE = (0.780, 0.252)
DAMAGE_STRIP = (787, 792)                     # 头像卡底部色条(像素行,1080 高)
DAMAGE_INNER = (392, 1528)                    # 面板内部的左右像素边界(外面是模糊的结算页背景,也有彩色)
DAMAGE_CARD_TOP = 697
DAMAGE_NUMBERS = (0.27, 0.64)                 # 伤害数字所在的纵向范围
DAMAGE_OCR = (0.18, 0.20, 0.64, 0.45)          # 只识别面板的标题和数字这一块(比整屏快)
DAMAGE_AXIS = 681                             # 柱子最底下一行(像素行;横轴线是 682~683 行)
DAMAGE_BAR_MIN = 3                            # 柱子有这么高(最高那根约 320 像素,3 像素约是它的 1%)才算有像样的伤害


TRAIT_MIN = 0.75              # 羁绊图案匹配分到这么多才算认出(实机认对的 0.81~0.88;只比 DAMAGE_TRAITS 时第二名最高 0.50)
TRAIT_SIZES = range(30, 52, 3)  # 羁绊图案在格子里约 30~50 像素见方
TRAIT_WHITE_DROP = 60         # 图案:比格子里最亮的(第 99 百分位)暗不到这么多
TRAIT_WHITE_FLOOR = 150


@dataclass
class Damage:
    name: str | None          # 头像认出的角色名 / 羁绊名;认不出是 None
    value: float | None       # 伤害;数字没读出是 None
    trait: bool = False       # 是羁绊打出的伤害


# 会自己打伤害、会出现在伤害统计里的羁绊(维护者 2026-12-06:只认这几个)。
# 仙舟舰队的星槎、持续伤害的深红荆棘、云上五骁的五骁连携(羁绊说明写着「攻击敌方全体」),开拓银轨的列车、
# 双龙吟的合击、追击的斩杀(维护者);梦境交织的共舞、击破的额外击破伤害不单独成格(维护者)。
# 群攻的【灵魂】转移的伤害也单独成格(2026-12-07 那局录像:1-1 起每场都有,原来按角色认成了灵砂)。
# 奇兽花园的奇美拉打出的伤害也单独成格(2026-12-11 那局每场都有,原来按角色认成了长夜月)。
DAMAGE_TRAITS = ("仙舟舰队", "持续伤害", "开拓银轨", "云上五骁", "双龙吟", "追击", "群攻", "奇兽花园")

_TRAIT_ICONS: list[tuple[str, np.ndarray]] | None = None


def trait_icons() -> list[tuple[str, np.ndarray]]:
    """知识库同步下来的、会打伤害的羁绊(DAMAGE_TRAITS)的图标(白色图案、透明底):(羁绊名, 图案的遮罩)。
    没同步过是空表。"""
    global _TRAIT_ICONS
    if _TRAIT_ICONS is None:
        import sqlite3

        from .. import paths

        names: dict[str, str] = {}
        if paths.knowledge_db().exists():
            con = sqlite3.connect(f"file:{paths.knowledge_db()}?mode=ro", uri=True)
            try:
                names = {str(k): v for k, v in con.execute("SELECT id, name FROM traits")}
            finally:
                con.close()
        _TRAIT_ICONS = [(names[f.stem], trait_mask(Image.open(f)))
                        for f in sorted((paths.templates_dir() / "traits").glob("*.png"))
                        if names.get(f.stem) in DAMAGE_TRAITS]
    return _TRAIT_ICONS


def trait_mask(icon: Image.Image) -> np.ndarray:
    return (np.asarray(icon.convert("RGBA"))[..., 3] > 128).astype(np.uint8) * 255


def identify_trait(card: np.ndarray, icons: list[tuple[str, np.ndarray]]) -> tuple[str | None, float]:
    """羁绊格(RGB)是 icons 里的哪个羁绊:取格子里最白的像素当图案(不看菱形的底色,档位颜色不同也一样认),
    每个图标缩放成几种大小在格子里滑动找最像的。面板上飘的蓝色三角会挡住一部分,滑动匹配扛得住。
    亮度阈值跟着格子里最亮的走:银色菱形本身就偏白(约 (127,137,173)),固定阈值会把菱形也算进图案。"""
    hsv = cv2.cvtColor(card, cv2.COLOR_RGB2HSV)
    bright = max(TRAIT_WHITE_FLOOR, float(np.percentile(hsv[..., 2], 99)) - TRAIT_WHITE_DROP)
    white = ((hsv[..., 1] < 70) & (hsv[..., 2] > bright)).astype(np.uint8) * 255
    best: tuple[str | None, float] = (None, -1.0)
    for name, mask in icons:
        for size in TRAIT_SIZES:
            t = cv2.resize(mask, (size, size), interpolation=cv2.INTER_AREA)
            if t.shape[0] > white.shape[0] or t.shape[1] > white.shape[1]:
                continue
            score = float(cv2.matchTemplate(white, t, cv2.TM_CCOEFF_NORMED).max())
            if score > best[1]:
                best = (name, score)
    return best


def damage_value(text: str) -> float | None:
    """「6910.6万」→ 69106000;「1.2亿」。不带「万」「亿」的(「0」「1」「9999」)不到 1 万,占比可以忽略,按 0 算
    (维护者 2026-12-06);不是数字返回 None。"""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(万|亿)?", text.strip().replace(",", ""))
    if m is None:
        return None
    return float(m.group(1)) * {"万": 1e4, "亿": 1e8}[m.group(2)] if m.group(2) else 0.0


def _bar_height(image: Image.Image, cx: float) -> int:
    """这一列的柱子从横轴往上有多高(像素)。柱子是粉、蓝渐变的亮色,背景深灰。"""
    x = round(cx * 1920)
    col = np.asarray(image)[:DAMAGE_AXIS + 1, x - 4:x + 5].max(axis=2).mean(axis=1)
    height = 0
    for v in col[::-1]:
        if v < 60:
            break
        height += 1
    return height


def damage_cards(image: Image.Image) -> list[tuple[int, int]]:
    """面板里每张头像卡的左右像素边界(按 1920 宽)。卡底部有一条按费用上色的色条,背景是深灰。
    只看亮度不看饱和度:1 费卡的色条是灰色的(约 (128,130,145),2026-12-06 那局 1-1 三张 1 费卡一张都没找到)。"""
    img = image.convert("RGB")
    if img.size != (1920, 1080):
        img = img.resize((1920, 1080))
    left, right = DAMAGE_INNER
    strip = cv2.cvtColor(np.asarray(img)[DAMAGE_STRIP[0]:DAMAGE_STRIP[1], left:right], cv2.COLOR_RGB2HSV)
    on = (strip[..., 2] > 90).mean(axis=0) > 0.6
    cards, start = [], None
    for i, v in enumerate(list(on) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if 60 <= i - start <= 110:
                cards.append((start + left, i + left))
            start = None
    return cards


def _column_number(image: Image.Image, cx: float, ocr: Ocr) -> str:
    """一列里柱子上方的白色数字(背景深灰)。柱子底部的渐变偏白,也会被当成白字,但数字总在柱子上方:
    取最上面那一段连续的白行,裁出来做单行识别。"""
    x0, x1 = round((cx - 0.03) * 1920), round((cx + 0.03) * 1920)
    y0, y1 = round(DAMAGE_NUMBERS[0] * 1080), round(DAMAGE_NUMBERS[1] * 1080)
    hsv = cv2.cvtColor(np.asarray(image)[y0:y1, x0:x1], cv2.COLOR_RGB2HSV)
    white = (hsv[..., 2] > 170) & (hsv[..., 1] < 60)
    rows = white.sum(axis=1) >= 2
    best, start = None, None
    for i, on in enumerate(list(rows) + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if 8 <= i - start <= 40:
                best = (start, i)
                break
            start = None
    if best is None:
        return ""
    cols = np.nonzero(white[best[0]:best[1]].any(axis=0))[0]
    box = (x0 + max(0, cols.min() - 8), y0 + best[0] - 6, x0 + cols.max() + 9, y0 + best[1] + 6)
    return ocr.line(image.crop(box), min_score=0.5)


def _split_numbers(boxes: list[TextBox]) -> list[TextBox]:
    """相邻两列的数字挨得近时会识别成一个框(2026-12-07 那局 2-7:「1572.2万 860.1万」,后一列就漏了):
    按空格拆开,横坐标按字数在框里分。"""
    out = []
    for b in boxes:
        parts = b.text.split()
        if len(parts) < 2 or any(damage_value(p) is None for p in parts):
            out.append(b)
            continue
        left, step, at = b.x - b.w / 2, b.w / len(b.text), 0
        for part in parts:
            start = b.text.index(part, at)
            at = start + len(part)
            out.append(TextBox(part, left + step * (start + at) / 2, b.y, step * len(part), b.h, b.score))
    return out


def damage_stats(image: Image.Image, boxes: list[TextBox], ocr: Ocr, portraits=None,
                 traits: list[tuple[str, np.ndarray]] | None = None,
                 lineup: Collection[str] | None = None) -> list[Damage] | None:
    """读开着的「数据统计」面板;没打开返回 None。数字按列配给头像,头像用阵容的头像库认。

    只认带「万」「亿」的数,其余按 0(维护者 2026-12-06,加快识别):单独的「0」「1」整屏检测常漏,不去补读;
    只有柱子看得出来(够 1% 的量)、整屏又没读到带「万」的数时,才在那一列里补读一次。
    头像只给会点名的人认(占比到 1% 的,见 damage_text),认头像比识别文字慢。
    羁绊格底下没有色条,找不到卡:上方有带「万」的数、下方没有角色卡的列,先按羁绊图标认,认不出再按角色认
    (2026-12-06 那局 1-5~1-7 三场都漏了仙舟舰队这一列,1-7 它是伤害第一)。traits 不给时用知识库的羁绊图标。
    lineup:这场出战的角色名。面板里的卡比棋盘上的小,头像分数普遍偏低,先在出战的人里认,认不出再在全部角色里认
    (2026-12-07 那局试用的千冶•刃每场都认成了没上场的灵砂:灵砂 0.77、千冶•刃 0.75)。"""
    if find(boxes, "^数据统计$", region=DAMAGE_PANEL_TITLE) is None:
        return None
    big = image.convert("RGB")
    if big.size != (1920, 1080):
        big = big.resize((1920, 1080))
    rgb = np.asarray(big)
    numbers = [b for b in _split_numbers(boxes) if DAMAGE_NUMBERS[0] <= b.y <= DAMAGE_NUMBERS[1] and damage_value(b.text)]
    cards = damage_cards(big)
    found: dict[tuple[int, int], str | None] = {}     # 羁绊格 → 认出的羁绊名
    for b in numbers:
        x = round(float(b.x) * 1920)
        if all(abs(x - (x0 + x1) / 2) > 30 for x0, x1 in cards):
            col = (x - 41, x + 41)
            name, score = identify_trait(rgb[DAMAGE_CARD_TOP:DAMAGE_STRIP[1], col[0]:col[1]],
                                         trait_icons() if traits is None else traits)
            if score >= TRAIT_MIN:
                found[col] = name
            cards.append(col)
    cards.sort()
    out = []
    for x0, x1 in cards:
        cx = (x0 + x1) / 2 / 1920
        near = [b for b in numbers if abs(b.x - cx) < 0.03]
        value = damage_value(min(near, key=lambda b: abs(b.x - cx)).text) if near else 0.0
        if not value and _bar_height(big, cx) >= DAMAGE_BAR_MIN:
            value = damage_value(_column_number(big, cx, ocr))
        out.append(Damage(found[(x0, x1)], value, trait=True) if (x0, x1) in found else Damage(None, value))
    total = sum(r.value or 0.0 for r in out)
    if portraits is not None and total > 0:
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        for (x0, x1), r in zip(cards, out, strict=True):
            if r.trait:
                continue
            if r.value is None or r.value / total >= NAMED_SHARE:
                rid, _ = portraits.identify(bgr[DAMAGE_CARD_TOP:DAMAGE_STRIP[1], x0:x1], only=lineup)
                r.name = portraits.names.get(rid) if rid else None
    return out


NAMED_SHARE = 0.005     # 占比到这么多(四舍五入是 1%)才点名


def damage_text(rows: list[Damage]) -> str:
    """「云璃 88%、砂金•戏浪 10%、万敌 1%,其余 4 人不到 1%」。不到 1% 的不点名(奶、辅助本来就没伤害)。"""
    known = [r for r in rows if r.value is not None]
    total = sum(r.value for r in known)
    if not known or total <= 0:
        return ""
    shares = sorted((((f"{r.name}(羁绊)" if r.name else "认不出的羁绊") if r.trait else (r.name or "认不出的角色"),
                      r.value / total) for r in known), key=lambda t: -t[1])
    named = [f"{n} {s:.0%}" for n, s in shares if s >= NAMED_SHARE]
    rest = len(shares) - len(named)
    text = "、".join(named) + (f",其余 {rest} 人不到 1%" if rest else "")
    missing = len(rows) - len(known)
    return text + (f"({missing} 人的数字没读出,不算在内)" if missing else "")


def read_damage(device, ocr: Ocr, log: Callable[[str], None], boxes: list[TextBox], portraits=None,
                debug: Path | None = None, lineup: Collection[str] | None = None) -> list[Damage] | None:
    """在节点结算页点开「数据统计」面板读每个人的伤害,再点 X 关掉。打不开返回 None。lineup:这场出战的角色名。"""
    header = find(boxes, "^数据统计$", region=(0.5, 0.45, 0.3, 0.15))
    device.click(*((float(header.x) + DAMAGE_BUTTON_DX, float(header.y)) if header is not None else DAMAGE_BUTTON_DEFAULT))
    shot, rows = None, None
    for wait in (0.8, 0.8):
        time.sleep(wait)
        shot = device.grab()
        rows = damage_stats(shot.image, ocr(shot.image, DAMAGE_OCR), ocr, portraits, lineup=lineup)
        if rows is not None:
            break
    if rows is None:
        log("读伤害统计:没有打开数据统计面板")
        return None
    for _ in range(2):
        device.click(*DAMAGE_CLOSE)
        time.sleep(0.6)
        if find(ocr(device.grab().image, DAMAGE_PANEL_TITLE), "^数据统计$", region=DAMAGE_PANEL_TITLE) is None:
            break
    else:
        log("读伤害统计:数据统计面板没关掉")
    total = sum(r.value or 0.0 for r in rows)
    if shot is not None and (not rows or any(r.value is None or (r.name is None and total and r.value / total >= NAMED_SHARE)
                                             for r in rows)):
        _save(debug, "伤害统计", shot.image)      # 数字没读出、要点名的人头像认不出:留一张图核对
    return rows

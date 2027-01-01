"""装备栏:右上角的装备格子,用知识库的官方装备图标做模板匹配。

布局(1920x1080,2026-11-14 实测):最上面一行是两个带数量角标的道具(不是装备,跳过);装备从 (1845, 248) 起
先从上往下排一列(每格约 76.5 像素),排满再往左一列(每列约 79.75 像素)。
格子里的装备被用掉后,后面的往前顺移。

实测:轮滑鞋 0.88、红钻 0.68(第二名 0.43),空格最高 0.28;4 格约 0.3 秒。
格子右下角的星核猎手角标和特权 V 分开识别,装备名仍按图标本体匹配。
合成:把一件拖到另一件上,弹出「A + B = C」确认框,点 ✓ 后装备栏会重新排序(成品不一定在原来的编号上)。

格子里有没有东西和认出是什么分开判断(2026-11-19):原来认不出就当空格、读到这里为止,开出星核猎手后
发放的剧本装备(右下角带羁绊角标)排到第 1 格时,整个装备栏被读成「空」,合成也被误报成没成功(2026-11-18 那局)。
现在有没有东西看格子的方框边线,认不出的照样占一格、报「认不出」;比图标时右下角的角标不参与比较。

骇客改件(2026-11-24):银狼LV.999 的骇入效果选完是一件「骇客改件」,先进装备栏,拖给银狼才生效。官方装备数据里
没有它,原来一直报「认不出」,模型不知道是什么,常常整局没穿(2026-11-16、11-24 两局)。它们右下角都有同一个白色
「C」形银狼徽标(LV.3 是橙底),按这个角标认,名字统一报「骇客改件」;具体是哪一件,本局经历里骇入效果那一行有。

变种角标(2026-12-11 重做):每种变种是「边框颜色 + 右下角色块 + 白色徽标」——特权青→蓝框、蓝角白 V,阿哈粉红框、
粉角白面具,星核猎手剧本紫框、淡紫角白徽标(自己合成的同名剧本装备是黄角),骇客蓝框白 C,黄金大饭店改件青绿框
厨师帽,列车改件金框头盔;普通简易装备灰框,进阶装备金框。原来按「剧本 → 阿哈 → 都不是就看白色 V」逐级判断,
而白色 V 只数右下角够不够白,任何带白色徽标的装备都满足(实测阿哈、剧本、骇客、餐品改件全报有 V,星航履、
掩体生成枪、未唱名面具的图标本身也会),角标模板一没匹配上就被报成特权(2026-12-11 实时画面里红烧狮子头报成
「·特权」)。现在先按类别限定能有哪些变种(特权、剧本只看进阶装备,阿哈看简易和进阶装备,改件、星徽、钻石不看),
再看徽标模板和右下角色块:特权要 V 的形状够白、底下是蓝色。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

from .files import imread
from .memo import Memo, digest, pmap_each
from .ocr import TextBox, find

COL_X = 1845          # 第一列格子中心(像素)
COL_STEP = 79.75      # 往左一列
# 按住一件装备时,能和它合成的每件左边会冒出成品预览小图标(约 50 像素宽),把更左边的列整体往左挤开这么多
# (维护者 2026-12-29 截图:第二列中心从 1765 挪到约 1723,原来的位置上是右列那件的预览图标)
COMPOSE_SHIFT = 42
ROW_Y = 248           # 第一行格子中心
# 游戏里追踪了装备时,右上角出现「装备追踪中」,装备栏整体下移约 23 像素(M7A currency_wars_ui._inventory_column;
# issue #6 外部用户实测第 1 格被推到 268~274,原来按 248 读到空、整个装备栏报「(空)」)
TRACKING_ROW_Y = 271
TRACKING_REGION = (1695 / 1920, 99 / 1080, 205 / 1920, 49 / 1080)   # 「装备追踪中」所在区域(x, y, 宽, 高)
ROW_STEP = 76.5
ROWS = 6
COLS = 4
HALF = 35             # 格子 70x70
SIZES = (52, 58, 64, 70)  # 官方图标(128x128)在格子里显示的大小;进阶装备、星徽的图标铺满整格(70)
BADGE = 0.32          # 比图标时右下角这么大比例不参与:剧本装备右下角有羁绊角标(带角标的武器大师 0.27→0.60)
FRAME_R = 40          # 判断有没有东西:看格子中心 ±40 像素里方框的四条边
FRAME_BAND = (30, 40)  # 边线离中心的距离范围(格子 70x70,边线在 ±35 附近)
FRAME_EDGE = 40       # 算作边线的亮度梯度
FRAME_HIT = 0.6       # 四条边都要有这么大比例的像素是边线(实测有装备的 0.96~1.0,空格最高 0.16)
MIN_SCORE = 0.5
MIN_GAP = 0.1         # 第一名要比第二名(不同装备)高出这么多,才算认得出
EMBLEM_INNER = 0.25   # 星徽之间分不开时只比图标中间一半:四边各裁掉这么多
CONFIRM = Path(__file__).resolve().parents[1] / "assets" / "equipment" / "compose-confirm.png"
# 官方接口里没有的装备(knowledge/equipment.yaml)的图标:从实机截图裁的装备栏格子,文件名是补充里的 id
EXTRA_TEMPLATES = CONFIRM.with_name("extra")
SCRIPT_BADGE = CONFIRM.with_name("script-badge.png")
SCRIPT_BADGE_SCORE = 0.75   # 徽标模板这么像就算有这个角标(剧本、阿哈、骇客通用)
# 模板差一点、右下角色块颜色对得上也算(动画、悬停高亮时模板分会掉)。2026-12-11 统计 40 格实机:
# 各自的角标 0.83~1.00,别的格子阿哈模板最高 0.59、剧本 0.40、骇客 0.45
BADGE_MAYBE = 0.62
# 欢愉的【阿哈装备】右下角是粉色面具角标(2026-11-19 那局 2-5、3-2 的以太钻头、轮滑鞋,原来被当成特权的 V)。
AHA_BADGE = CONFIRM.with_name("aha-badge.png")
# 骇客改件右下角的银狼徽标,取自 2026-11-19 那局 1-8 的数据拷贝仪LV.2。数据拷贝仪、病毒防火墙、炫酷墨镜(含 LV.3 橙底)、
# 破解芯片共 24 格 0.86~0.98,其他装备(含剧本装备、阿哈装备)最高 0.44
HACK_BADGE = CONFIRM.with_name("hack-badge.png")
HACK_MOD = "骇客改件"
PRIVILEGE = "·特权"
# 星核猎手羁绊详情(点左侧羁绊图标打开)顶部的 3 个图标就是本局揭示的剧本装备,只有图标没有名字(2026-12-11 实机,
# 约 72x72;点图标弹出的装备卡上名字和模板认出的一致)
SCRIPT_PANEL_TITLE = (0.15, 0.11, 0.12, 0.06)   # 详情标题「星核猎手」所在区域(x, y, 宽, 高)
SCRIPT_PANEL_ICONS = ((281, 259), (367, 259), (453, 259))
# 各类别可能带的变种:简易装备不会变特权(维护者 2026-12-11),剧本装备都是进阶装备;阿哈装备是从商店买的简易装备,
# 在阿哈身上合成后、被阿哈·拆装扳手取下时是进阶装备。认不出图标(或没有类别数据)时只认剧本和阿哈
VARIANTS = {"进阶装备": frozenset({"privileged", "scripted", "aha"}), "简易装备": frozenset({"aha"})}
UNKNOWN_VARIANTS = frozenset({"scripted", "aha"})
CORNER = 49                # 右下角色块:格子 70x70 里 x、y 都 ≥ 49 的那块(特权边框 svg 里实心角块从 30.5/44 起)
CORNER_WHITE = 190         # 色块里比这还白的是徽标本身,不算底色
# 特权版和普通版的官方图标是同一张图,区别只在格子外面套的那层边框(维护者 2026-11-16 从活动页的
# card-border-*.svg 看出来):特权边框右下角是蓝色实心角块,上面一个白色 V(V 中间还有个四角星)。样张存在
# assets/borders/,见那里的 README。V 是矢量图形,按它的形状做掩码看够不够白;只看白不够(带白色徽标的都满足),
# 还要角块是蓝的。下面是特权边框(44 视口)里那个白色 V 的路径,按 70x70 等比换算。
V_PATH = ((30.9053, 30.2451), (35.0544, 39.1594), (39.3274, 30.2451), (41.833, 30.2451),
          (36.356, 41.7632), (33.7529, 41.7632), (28.2773, 30.2451))
V_SVG = 44.0               # 上面的路径用的视口边长
V_WHITE = 195              # V 是纯白(V 的渲染带阴影,留一点余量);边框的渐变色达不到这个亮度
V_HIT = 0.5                # 掩码里这么多比例的像素够白,就算有 V【待核实:还没有实机特权装备样张校准】


def family(name: str) -> str:
    return name.removesuffix(PRIVILEGE)


@dataclass
class Item:
    index: int            # 从 1 开始
    x: float              # 格子中心(归一化)
    y: float
    id: str | None
    name: str | None      # 认不出时为 None
    category: str = ""
    score: float = 0.0
    privileged: bool = False   # 右下角有 V:特权版,效果翻倍
    scripted: bool = False    # 右下角有星核猎手角标
    aha: bool = False         # 右下角有欢愉的面具角标:阿哈装备
    hacked: bool = False      # 右下角有银狼徽标:骇客改件,拖给银狼LV.999 才生效
    guessed: bool = False     # 图标没认出,名字是合成时按配方推断的


def grid_top(boxes: list[TextBox]) -> int:
    """按当前帧的「装备追踪中」估计首格高度,读图时再用边框校准。"""
    return TRACKING_ROW_Y if find(boxes, "装备追踪中", region=TRACKING_REGION) is not None else ROW_Y


def _aligned_top(img: np.ndarray, hint: int) -> int:
    """按首格上下边框的对称位置校准整栏。偏几像素仍能通过 occupied,但裁图会切掉图标或角标。"""
    # 只搜第一行:允许追踪提示再往下挤半格,不碰正常布局的第二行。
    bottom = TRACKING_ROW_Y + HALF
    strip = img[:bottom + FRAME_R, COL_X - 25:COL_X + 25]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    edges = np.median(np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1)), axis=1)
    # 同时有上下两条直边才得高分,避免被道具栏或下一格的单条强边带偏。
    ys = np.arange(bottom, ROW_Y - 1, -1)
    radii = range(HALF - 3, HALF + 3)
    scores = sum(np.minimum(edges[ys - r], edges[ys + r]) for r in radii) / len(radii)
    best = int(scores.argmax())
    y = int(ys[best])
    if y == hint or scores[best] < FRAME_EDGE or not occupied(img, COL_X, y):
        return hint
    return y


def cell_center(index: int, top: int = ROW_Y) -> tuple[float, float]:
    """第 index 格(从 1 开始)的中心,归一化坐标。"""
    col, row = divmod(index - 1, ROWS)
    return (COL_X - col * COL_STEP) / 1920, (top + row * ROW_STEP) / 1080


def compose_drag(a: Item, b: Item, *, reverse: bool = False) -> tuple[Item, Item, float]:
    """合成 a、b 时从哪件拖到哪件、落点的 x(归一化):(拖起的, 目标, x)。

    按住以后左边的列会被预览图标挤开(COMPOSE_SHIFT),照原位置放会落在右列同一行那件上、合成错东西。
    第一列不动,所以跨列时从左列拖到右列(同 M7A);目标只能在左边的列时(同列,或 reverse 反过来重试),
    落点取挤开前后两个位置的中间:右边的列有没有东西能合成、挤没挤开,都落在目标格子里。"""
    src, dst = a, b
    col_a, col_b = (a.index - 1) // ROWS, (b.index - 1) // ROWS
    if col_a < col_b:
        src, dst = b, a
    if reverse:
        src, dst = dst, src
    col = (dst.index - 1) // ROWS
    shift = COMPOSE_SHIFT * col - COMPOSE_SHIFT / 2 if col else 0
    return src, dst, dst.x - shift / 1920


def in_equipment_bar(x: float, y: float) -> bool:
    """(x, y) 是不是落在装备栏的格子上(归一化坐标;装备栏下移时也算)。"""
    left, right = COL_X - (COLS - 1) * COL_STEP - HALF, COL_X + HALF
    top, bottom = ROW_Y - HALF, TRACKING_ROW_Y + (ROWS - 1) * ROW_STEP + HALF
    return left <= x * 1920 <= right and top <= y * 1080 <= bottom


def privilege_confirm(boxes: list[TextBox]) -> TextBox | None:
    return find(boxes, "^确认选择$", region=(0.65, 0.43, 0.24, 0.15))


def privilege_panel(boxes: list[TextBox]) -> bool:
    """强化选择覆盖备战界面；道具说明浮窗的标题不在上方居中。"""
    return find(boxes, "^特权赋予卡$", region=(0.33, 0.01, 0.40, 0.07)) is not None and (
        privilege_confirm(boxes) is not None
        or find(boxes, r"^请选择\s*[1一]\s*个", region=(0.33, 0.07, 0.40, 0.07)) is not None
    )


def privilege_options(boxes: list[TextBox]) -> list[TextBox]:
    return [b for b in boxes if 0.19 <= b.x <= 0.87 and 0.25 <= b.y <= 0.35 and b.text.endswith("·特权")]


def _bgr(image: Image.Image) -> np.ndarray:
    im = image.convert("RGB")
    if im.size != (1920, 1080):
        im = im.resize((1920, 1080))
    return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)


class EquipmentReader:
    def __init__(self, templates_dir: Path, names: dict[str, str], categories: dict[str, str] | None = None):
        self.top = ROW_Y     # 读图前是预估高度,读完是本帧标号和拖动用的首格中心
        self.names = names
        self.categories = categories or {}
        self.script_badge = imread(str(SCRIPT_BADGE), cv2.IMREAD_GRAYSCALE)
        self.aha_badge = imread(str(AHA_BADGE), cv2.IMREAD_GRAYSCALE)
        self.hack_badge = imread(str(HACK_BADGE), cv2.IMREAD_GRAYSCALE)
        self.templates: dict[str, list[np.ndarray]] = {}
        for p in sorted(Path(templates_dir).glob("*.png")) + sorted(EXTRA_TEMPLATES.glob("*.png")):
            t = imread(str(p), cv2.IMREAD_UNCHANGED)
            if t is None or p.stem not in names:
                continue
            if t.ndim == 3 and t.shape[2] == 4:   # 透明背景铺到深色底上,和游戏里的格子接近
                a = t[:, :, 3:4] / 255.0
                t = (t[:, :, :3] * a + np.array([30, 24, 28]) * (1 - a)).astype(np.uint8)
            self.templates[p.stem] = [cv2.resize(t, (s, s), interpolation=cv2.INTER_AREA) for s in SIZES]
        self.masks = {s: _badge_mask(s) for s in SIZES}
        # 本局星核猎手揭示的剧本装备名(去掉「·特权」):与它们同名的装备都是剧本装备(羁绊备注原文),
        # 自己合成的同名装备角标是黄色、和发放的淡紫角标不同,所以按名字标,不只靠角标
        self.script_names: set[str] = set()
        self._memo = Memo(256)   # 格子像素 → 认出的装备(模板库建好后不变)

    def identify(self, cell: np.ndarray) -> tuple[str | None, float, tuple | None]:
        """返回(装备 id, 分数, 匹配位置)。特权版和普通版的官方图标完全一样,按「家族」(去掉「·特权」)比,
        认出时报普通版;是不是特权版另看右下角的 V。

        先整张图标比;认不出再遮掉右下角(角标)比一次。带遮罩的比法慢 3 倍多(每格约 0.27 秒),
        只给认不出的格子用。像素和以前见过的格子一模一样时直接用上次的结果(见 memo.py)。"""
        key = (len(self.templates), digest(cell))
        found = self._memo.get(key)
        if found is None:
            found = self._rank(cell, masked=False)
            if found[0] is None:
                found = self._rank(cell, masked=True)
            self._memo.put(key, found)
        return found

    def _score(self, cell: np.ndarray, ts: list[np.ndarray], masked: bool) -> tuple[float, tuple | None]:
        """一件装备几档大小的模板里最像的一次:(分数, (模板, 位置))。"""
        score, where = -1.0, None
        for t in ts:
            if t.shape[0] > cell.shape[0] or t.shape[1] > cell.shape[1]:
                continue
            if masked:
                r = cv2.matchTemplate(cell, t, cv2.TM_CCOEFF_NORMED, mask=self.masks[t.shape[0]])
                r = np.nan_to_num(r, nan=-1.0, posinf=-1.0, neginf=-1.0)   # 遮罩下的平坦区域会算出 inf
            else:
                r = cv2.matchTemplate(cell, t, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(r)
            if mx > score:
                score, where = float(mx), (t, loc)
        return score, where

    def _rank(self, cell: np.ndarray, masked: bool) -> tuple[str | None, float, tuple | None]:
        keys = list(self.templates)
        # 一百多件装备分给几个线程同时比(见 memo.py),汇总仍按原来的顺序
        scored = pmap_each(lambda k: self._score(cell, self.templates[k], masked), keys)
        best: dict[str, tuple[float, str, tuple]] = {}
        for k, (score, where) in zip(keys, scored, strict=True):
            fam = family(self.names[k])
            prefer = not self.names[k].endswith(PRIVILEGE)
            if fam not in best or (score, prefer) > (best[fam][0], not self.names[best[fam][1]].endswith(PRIVILEGE)):
                best[fam] = (score, k, where)
        ranked = sorted(best.values(), key=lambda v: v[0], reverse=True)
        if not ranked or ranked[0][0] < MIN_SCORE:
            return None, ranked[0][0] if ranked else 0.0, None
        second = ranked[1][0] if len(ranked) > 1 else 0.0
        if ranked[0][0] - second < MIN_GAP:
            if len(ranked) > 1 and self._emblem(ranked[0][1]) and self._emblem(ranked[1][1]):
                return self._rank_emblem(cell, ranked[0][0])
            return None, ranked[0][0], None
        return ranked[0][1], ranked[0][0], ranked[0][2]

    def _emblem(self, key: str) -> bool:
        return self.categories.get(key) == "星徽" or self.names.get(key, "").endswith("星徽")

    def _rank_emblem(self, cell: np.ndarray, whole: float) -> tuple[str | None, float, tuple | None]:
        """星徽的金色外框和底盘都一样,整张比时彼此只差 0.07(2026-12-07 那局小小巨人星徽 0.80,
        幻月游戏、召唤星徽 0.73,认不出),区别在中间的白色符号和底色:只拿图标中间一半去比
        (小小巨人星徽 0.84,第二名 0.54)。"""
        scores: list[tuple[float, str]] = []
        for k, ts in self.templates.items():
            if not self._emblem(k):
                continue
            score = -1.0
            for t in ts:
                s = t.shape[0]
                a = round(s * EMBLEM_INNER)
                inner = t[a:s - a, a:s - a]
                score = max(score, float(cv2.matchTemplate(cell, inner, cv2.TM_CCOEFF_NORMED).max()))
            scores.append((score, k))
        scores.sort(reverse=True)
        if not scores or scores[0][0] < MIN_SCORE or (len(scores) > 1 and scores[0][0] - scores[1][0] < MIN_GAP):
            return None, whole, None
        return scores[0][1], scores[0][0], None

    def has_script_badge(self, cell: np.ndarray) -> bool:
        """在格子右下角匹配星核猎手角标。"""
        return self.badge_score(cell, self.script_badge) >= SCRIPT_BADGE_SCORE

    def has_aha_badge(self, cell: np.ndarray) -> bool:
        """在格子右下角匹配阿哈装备的面具角标。"""
        return self.badge_score(cell, self.aha_badge) >= SCRIPT_BADGE_SCORE

    def has_hack_badge(self, cell: np.ndarray) -> bool:
        """在格子右下角匹配骇客改件的银狼徽标。"""
        return self.badge_score(cell, self.hack_badge) >= SCRIPT_BADGE_SCORE

    @staticmethod
    def badge_score(cell: np.ndarray, template: np.ndarray | None) -> float:
        """徽标模板在格子右下角的最高匹配分(灰度,只比形状)。"""
        if template is None:
            return -1.0
        corner = cv2.cvtColor(cell[42:, 45:], cv2.COLOR_BGR2GRAY)
        return float(cv2.matchTemplate(corner, template, cv2.TM_CCOEFF_NORMED).max())

    def variants(self, cell: np.ndarray, category: str) -> tuple[bool, bool, bool]:
        """(特权, 星核猎手剧本, 阿哈)。category 为空表示图标没认出(或没有类别数据)、类别不知道。

        先按类别限定能有哪些变种(VARIANTS);徽标模板够像就算,差一点时要右下角色块的颜色也对得上;
        特权最后看:V 的形状够白,而且底下是蓝色角块。三者互斥(同一个角上只有一个徽标)。"""
        allowed = VARIANTS.get(category, frozenset()) if category else UNKNOWN_VARIANTS
        if not allowed:
            return False, False, False
        color = corner_color(cell)
        aha_t = self.badge_score(cell, self.aha_badge)
        script_t = self.badge_score(cell, self.script_badge)
        aha = "aha" in allowed and aha_t >= script_t and (
            aha_t >= SCRIPT_BADGE_SCORE or (aha_t >= BADGE_MAYBE and is_pink(color)))
        scripted = "scripted" in allowed and not aha and (
            script_t >= SCRIPT_BADGE_SCORE or (script_t >= BADGE_MAYBE and is_violet(color)))
        privileged = ("privileged" in allowed and not (aha or scripted)
                      and is_blue(color) and self.has_v(cell))
        return privileged, scripted, aha

    @staticmethod
    def has_v(cell: np.ndarray) -> bool:
        """格子右下角有没有那个白色 V(特权版边框的标记)。

        按 card-border-5-b 里 V 的矢量形状生成掩码,看掩码覆盖的地方够不够白;边框本身是渐变(青蓝或金色),
        达不到 V 的白度,所以描边不会再被算进去(原来正是这样把普通装备判成特权的)。
        边框可能没完全铺满格子,掩码在 ±3 像素内平移取最好的一次。
        """
        mask = EquipmentReader._v_mask(cell.shape[:2])
        white = cell.min(axis=2) >= V_WHITE
        total = float(mask.sum())
        if not total:
            return False
        for dx in range(-4, 5):                     # 边框不一定完全铺满格子,平移掩码找最好的一次
            for dy in range(-4, 5):
                m = np.roll(np.roll(mask, dy, axis=0), dx, axis=1)
                if float((white & m).sum()) / total >= V_HIT:
                    return True
        return False

    @staticmethod
    def _v_mask(size: tuple[int, int]) -> np.ndarray:
        h, w = size
        k = w / V_SVG
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).polygon([(x * k, y * k) for x, y in V_PATH], fill=255)
        return np.asarray(mask) > 0

    def read(self, image: Image.Image) -> list[Item]:
        """从第 1 格往后读到第一个空格为止(装备从第 1 格起连续排)。有东西但认不出的格子报 name=None,照样占一格。
        每帧校准高度,包括不做文字识别的操作回执帧。"""
        img = _bgr(image)
        self.top = _aligned_top(img, self.top)
        cells: list[tuple[int, float, float, np.ndarray]] = []
        for index in range(1, ROWS * COLS + 1):
            x, y = cell_center(index, self.top)
            cx, cy = round(x * 1920), round(y * 1080)
            if not occupied(img, cx, cy):
                break
            cells.append((index, x, y, img[cy - HALF:cy + HALF, cx - HALF:cx + HALF]))
        return [self._item(c) for c in cells]

    def _item(self, cell_at: tuple[int, float, float, np.ndarray]) -> Item:
        index, x, y, cell = cell_at
        if self.has_hack_badge(cell):      # 官方装备里没有骇客改件,不用比图标
            return Item(index, x, y, None, HACK_MOD, hacked=True)
        key, score, _ = self.identify(cell)
        privileged, scripted, aha = self.variants(cell, self.categories.get(key, "") if key else "")
        if key is not None and not aha and family(self.names[key]) in self.script_names:
            scripted = True
        if key is None:
            return Item(index, x, y, None, None, score=score, scripted=scripted, aha=aha)
        return Item(index, x, y, key, self.names[key], self.categories.get(key, ""), score,
                    privileged=privileged, scripted=scripted, aha=aha)


    def read_script_panel(self, image: Image.Image) -> list[str | None]:
        """星核猎手羁绊详情顶部的 3 件剧本装备(名字去掉「·特权」;认不出的为 None)。"""
        img = _bgr(image)
        out: list[str | None] = []
        for cx, cy in SCRIPT_PANEL_ICONS:
            key, _, _ = self.identify(img[cy - 36:cy + 36, cx - 36:cx + 36])
            out.append(family(self.names[key]) if key else None)
        return out


def corner_color(cell: np.ndarray) -> tuple[int, int, int]:
    """右下角色块的底色(RGB),徽标本身的白色像素不算。cell 是 70x70 的 BGR。"""
    px = cell[CORNER:, CORNER:].reshape(-1, 3).astype(int)
    keep = px.min(axis=1) < CORNER_WHITE
    if int(keep.sum()) >= 20:
        px = px[keep]
    b, g, r = px.mean(axis=0)
    return int(r), int(g), int(b)


# 右下角色块的颜色(2026-12-11 实机):阿哈粉 (221,103,150)、(229,92,130);剧本淡紫 (212,96,240)、(193,109,212);
# 骇客蓝 (96,130,254);餐品改件青绿 (76,219,217);进阶装备金框的角是黄橙,如 (225,191,101);普通简易装备暗色。
# 特权的蓝角取自边框 svg(#322DFD 一端),还没有实机样张,门槛放宽
def is_pink(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return r >= 170 and r - g >= 60 and r - b >= 20


def is_violet(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return r >= 170 and b >= r - 10 and b - g >= 60


def is_blue(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return b >= 150 and b - r >= 60 and b - g >= 40


def _badge_mask(size: int) -> np.ndarray:
    mask = np.full((size, size), 255, np.uint8)
    cut = round(size * BADGE)
    mask[size - cut:, size - cut:] = 0
    return mask


def occupied(img: np.ndarray, cx: int, cy: int) -> bool:
    """(cx, cy) 这一格有没有东西:装备格子有一圈方框(不管什么品质、认不认得出),四条边都是贴着格子的直线;
    空格只有背景(幕布、星空),找不出四条直边。img 是 1920x1080 的 BGR。"""
    r = FRAME_R
    patch = img[cy - r:cy + r, cx - r:cx + r]
    if patch.shape[:2] != (2 * r, 2 * r):
        return False
    g = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)) > FRAME_EDGE
    gy = np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)) > FRAME_EDGE
    span = slice(r - 25, r + 25)
    for sign in (-1, 1):
        offsets = [r + sign * o for o in range(*FRAME_BAND)]
        if max(float(gy[o, span].mean()) for o in offsets) < FRAME_HIT:      # 上 / 下边
            return False
        if max(float(gx[span, o].mean()) for o in offsets) < FRAME_HIT:      # 左 / 右边
            return False
    return True


CONFIRM_MIN = 0.7          # 模板匹配的门槛(原来 0.8;界面稍微变一点就匹配不上,合成会误报「不能合成」)
CONFIRM_AREA = (1200, 100, 1920, 1040)   # 找 ✓ 的范围(像素):右侧一整条,原来只到 y=900


def find_compose_confirm(image: Image.Image, area: tuple[int, int, int, int] = CONFIRM_AREA) -> tuple[float, float] | None:
    """合成确认框里的 ✓ 按钮(归一化坐标);没有确认框时返回 None。area 是找的范围(像素):装备栏合成的框在右侧,
    阿哈的框贴在左上的阿哈面板旁边(vision.aha.CONFIRM_AREA)。"""
    t = imread(str(CONFIRM))
    if t is None:
        return None
    img = _bgr(image)
    x0, y0, x1, y1 = area
    roi = img[y0:y1, x0:x1]
    # 多尺度:界面缩放或分辨率不一样时,单一尺寸的模板会直接匹配不上(合成因此误报「不能合成」)
    best, hit = 0.0, None
    for scale in (0.8, 0.9, 1.0, 1.1, 1.2):
        tt = t if scale == 1.0 else cv2.resize(t, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if tt.shape[0] >= roi.shape[0] or tt.shape[1] >= roi.shape[1]:
            continue
        r = cv2.matchTemplate(roi, tt, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(r)
        if mx > best:
            best, hit = mx, (loc[0], loc[1], tt.shape[1], tt.shape[0])
    if hit is None or best < CONFIRM_MIN:
        return None
    lx, ly, tw, th = hit
    return (x0 + lx + tw / 2) / 1920, (y0 + ly + th / 2) / 1080


CANCEL_OFFSET = 115 / 1920   # ✗ 按钮在 ✓ 左边这么远(实测 1705 与 1820 像素)


def cancel_point(confirm: tuple[float, float]) -> tuple[float, float]:
    return confirm[0] - CANCEL_OFFSET, confirm[1]


def format_items(items: list[Item], coords: bool = False) -> str:
    """装备栏一行。coords 时每件后面带坐标:把道具(冶金炉、特权赋予卡等)拖到某件装备上时用作 drag 的终点。"""
    def one(i: Item) -> str:
        text = f"{i.index}号 {i.name or '认不出'}"
        if i.privileged:
            text += "·特权(效果翻倍)"
        category = ("拖给银狼LV.999才生效" if i.hacked else "星核猎手剧本装备" if i.scripted
                    else "阿哈装备" if i.aha else i.category)
        if category:
            text += f"({category})"
        return text + (f" ({i.x:.3f},{i.y:.3f})" if coords else "")
    return ";".join(one(i) for i in items) or "(空)"

"""备战阶段的语义动作:买、卖、移动、刷新、买经验、出战。设计见 docs/TECH_DESIGN.md 6.4。

模型只说「买商店第 2 格」「备战席 1 号 → 前台 3 号」,坐标由程序按棋盘布局换算(商店展开时棋盘位置不同),
执行后尽量确认效果,把结果交回模型。刷新商店后停下,让模型看了新商店再决定。
"""

from __future__ import annotations

import difflib
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from ..brain.screen_agent import ROLL_MAX, ROLL_REFRESHES, Action, action_text, slot_text
from .. import paths
from ..device import UserInterrupt, ViewChanged
from ..vision import aha as aha_view
from ..vision.annotate import AHA_PANEL
from ..vision.board import SHOP_X, Slot, occupied_slots, slot_changed, slots
from ..vision.cards import FIXED_UNITS
from ..vision.boxes import CLOSE_POINT, read_panel
from ..vision.equipment import (
    CONFIRM_AREA,
    PRIVILEGE,
    ROWS,
    EquipmentReader,
    Item,
    cancel_point,
    compose_drag,
    family,
    find_compose_confirm,
    format_items,
    privilege_panel,
)
from ..vision.hud import read_exp, read_gold, read_level
from ..vision.motion import frame_diff
from ..vision.ocr import Ocr, TextBox, find
from ..vision.shop import (aha_card, check_prices, format_shop, read_prices, read_shop, reread_names, shop_state,
                           two_star)
from .screens import SCREEN_NAMES, classify

SHOP_BUTTON = (0.845, 0.909)      # 右下「商店」/「收起」(同一个位置,1920x1080 实测)
BOARD_BLANK = (0.500, 0.550)      # 棋盘中间空白:点这里也能关掉商店(trail-cli 的 SHOP_CLOSE_POINT),按钮点不动时用它
READY_BUTTON = (0.946, 0.694)     # 「出战」,商店收起时
REFRESH_REGION = (0.78, 0.40, 0.12, 0.10)          # 商店右侧的「刷新」按钮(2026-11-16 实机约 0.842, 0.451)
REFRESH_PRICE_REGION = (0.80, 0.455, 0.10, 0.075)  # 「刷新」下面那个价格(约 0.852, 0.492)
NO_MONEY = r"金币不足|不足|余额不足"
SHOP_CARD_Y = 0.15
# 出战和别的操作一起发时的提醒:只在当轮执行结果里给,不记进本局经历(下一轮单独出战后经历里有「出战」)
READY_DEFERRED = "出战:这一轮没有出战。"
# 程序执行后能核对结果的操作:同一批里只有这些、而且都成功了,ready 就接着出战(报告 P1-6,维护者 2026-11-19 同意)
CHECKED = {"buy", "sell", "move", "buy_exp", "compose", "equip", "take"}
ITEM_PREFIX = "道具"      # 备战席里带「开启」的武装箱等道具(loop.perceive 标出来的),不是角色
MUST_PICK = "聘用书"      # 打开后必须选一个才能关闭的道具(维护者 2026-12-21),不能点开看完再留着
REFUSED = "不可调整|无法上阵|无法移动"   # 拖动被游戏拒绝时界面中间的提示(2026-11-15 实机:「当前情况下不可调整」)
BEHIND_SHOP = {"选择主角", "出战"}   # 右下的按钮,商店展开时被挡住(2026-11-16 外部 agent 实测:点了没反应)
UNDERSTAFFED = "人数未达上限"    # 出战时的「可出战角色人数未达上限,是否确认出战?」(实机文字在 0.498, 0.473)
# 备战席满了以后再得到的角色暂放在「出战」按钮左边,棋盘中间挂着红色提示「备战席已满,请出售角色或提升等级」
# (2026-12-06 外部用户那局 3-7:在 0.509, 0.494),这时点出战不会开始战斗。原来程序照样报「出战」,
# 模型以为是「多阶段备战」,又卖了几轮人才出战;另一局卡了三次出战后对局被暂停(issue #3)
BENCH_FULL = "备战席已满"
NOT_STARTED_FULL = ("没有出战:游戏提示「备战席已满」,多出来的角色暂放在「出战」按钮左边,这时点出战不会开始战斗。"
                    "先出售角色或把角色上场,腾出备战席(暂放的角色会自己进备战席),再发 ready")
NOT_STARTED = "没有出战:点了「出战」以后还停在备战界面,以截图为准(看看有没有提示或弹窗)"
# 读不到按钮(弹出动画没放完)时点的位置:S2 实机 2026-11-14 到 11-24 共 16 次都在这里。原来用 trail-cli 的
# (0.43, 0.572)、(0.57, 0.572),是 S1 的位置,点不到按钮:2026-11-24 那局 2-1 取消没点上,框还在
UNDERSTAFFED_CANCEL = (0.401, 0.621)
UNDERSTAFFED_CONFIRM = (0.618, 0.621)
# 操作后看回执(2026-11-20,参考 M7A 的 ACTION_POLL):每隔 POLL 秒截一张看预期的变化出现没有,出现就走;
# 原来是固定睡 0.5~1.2 秒、再等画面静止(至少两张截图隔 0.3 秒)、再整屏识别,一个上场要 2 秒多、卖一个 4 秒多。
# 回执一直不来时最多看这么多眼,之后照原来的方式核对和报告
POLL = 0.15
SHOP_TRIES = 12
BUY_TRIES = 8
EXP_TRIES = 8          # 买经验后最多看几眼金币有没有扣
EXP_PRICE = 4          # 买一次经验的常态价格(规则卡),还没扣过钱时按它估
EXP_MAX_PRESSES = 20   # buy_exp 按 level 买时最多按几次
EXP_PRICE_MAX = 10     # 一次经验扣的钱超过这个就是金币读错了
LEVEL_WAIT = 0.8       # 经验条读不出时,按完等多久再读等级(升级时等级数字要过一会儿才变)
MOVE_TRIES = 12
SELL_TRIES = 8
EQUIP_TRIES = 12
REFRESH_TRIES = 12
READY_TRIES = 8
# 点出战后最多等几秒离开备战界面:正常出战后备战画面还会残留 4~7 秒(2026-11-19 实机,见 loop 的 READY_SECONDS)
READY_WAIT = 10.0
READY_MAX_TRIES = 40      # 一眼约 0.3 秒,看满这么多眼也停(测试里不真睡)
# 买卡回执只看商店这一格变空(卡还在往备战席飞),实测录像(2026-12-06 3-4,5 帧/秒):
# 普通买卡落到备战席约 0.8 秒;凑满 3 张触发升星合成(备战席亮金光飞向目标、合成闪光散尽)约 2.4 秒。
# 不等完就结束这一轮(或紧接着动棋盘),主循环 settle 的整屏帧差拦不住局部金光,会截到合成中途逼出 recheck
# (2026-12-06 那局 2-2、3-2、3-4 三次 roll 升星全都撞上,2-4 单买 1 星也撞上落位动画报「星级待定」)
BUY_LAND_WAIT = 0.8
STAR_UP_WAIT = 2.4
STILL = 3.0      # 两眼之间画面平均差低于这个算静止(和等画面静止的标准一样)
PREP_BANNER = (0.0, 0.0, 0.45, 0.12)   # 左上角「备战阶段」
# 拖完把指针停到客户区左上角(M7A v2026.11.20 的 POINTER_REST,1920x1080 下 12 像素处,离屏幕角很远,不会触发急停):
# 指针停在卡上卡面会抬起,换位后核对目标格、读卡都会受影响
REST = (0.006, 0.011)
# 备战时会盖在棋盘上的界面:上场、下场凑出或拆掉羁绊时游戏弹出的选择框(梦境交织共舞、骇入效果、奇兽花园、
# 巡海游侠任命……)、开拓银轨盖上的开拓商店、奇遇伙伴横幅等。它们出来以后,后面的拖动、装备、点击都落在弹窗上:
# 2026-11-16~21 的对局里 30 多次,装备报「装备栏没有变化」、合成报「没有出现合成确认」、拿武装箱读到的是
# 骇入效果的选项、出战报了成功其实没出战(弹窗盖住了左上角「备战阶段」)
POPUPS = {"dance", "hack", "garden", "ranger", "clara_mod", "mentor", "dragon_bond", "rail_shop", "black_market",
          "equipment_reward", "privilege_choice", "spotlight_replace", "spotlight_info", "spotlight_choice", "tap_continue", "tap_close",
          "reward_limit", "empty_front", "quit_dialog"}
POPUP_NAMES = {"tap_continue": "点击空白处继续(奇遇伙伴横幅等)", "tap_close": "点击空白处关闭的面板",
               "reward_limit": "助燃券到上限的提示", "empty_front": "前台无角色的提示", "quit_dialog": "是否中断挑战"}
POPUP_TRIES = 4      # 上场、下场后看几眼有没有弹窗(弹窗有出场动画,一眼约 0.3 秒)
# 奇兽花园首次凑到 3/5/7/10 档时免费招聘一次:第三个人上场后头顶先冒橙色标记,约 2.1 秒后弹窗才开始淡入、
# 2.6 秒左右文字才读得出(2026-11-30 那局 1-1 的录像,10 帧/秒)。看 4 眼(约 1.4 秒)等不到,程序就把还没弹窗的
# 备战界面交给了模型,模型以为「招聘要到下个节点才结算」,白问了一轮。梦境交织的共舞、巡海游侠的任命也是
# 凑到档后过一会儿才弹(2026-12-18 那局 2-7、3-1 各多问了一轮 recheck)
LATE_POPUP_TRIES = 12
POPUP_TRAITS = ("奇兽花园", "梦境交织", "巡海游侠")
GARDEN = "奇兽花园"
POPUP_STOP = "画面上弹出了「{name}」,后面的操作先不做:先处理这个界面,回到备战后按新局面再发"
# 拖人以外的操作:弹窗挡住时不会自己报错(装备、合成报错的原因不对,点击、出战直接点在弹窗上)
NOT_DRAG = {"move", "sell", "wait"}


def understaffed_note(deployed: str | None) -> str:
    """「人数未达上限」点了取消以后给模型的说明(执行器和主循环共用)。"""
    seats = f"(上场 {deployed})" if deployed else ""
    return (f"没有出战:游戏提示「可出战角色人数未达上限」{seats},已点取消。要补人就先上场再出战;"
            "要少人出战就不改上场人数、再发一次 ready,程序会点确认")


@dataclass
class PrepareResult:
    results: list[str] = field(default_factory=list)
    marks: list[dict] = field(default_factory=list)
    ready: bool = False        # 已经点了出战,备战阶段结束
    observe: bool = False      # 刷新了商店等:停下来让模型看新界面
    held: bool = False         # 暂停期间画面变了,剩下的操作没做
    occupied: dict[tuple[str, int], str] | None = None   # 执行完以后各格子里是谁(认不出阵容时为 None)
    equipped: list[tuple[str, str]] = field(default_factory=list)   # (角色, 装备):这次给谁装了什么
    seen: dict[int, tuple[str, list[str]]] = field(default_factory=dict)   # 备战席几号:(道具名, 选项)
    taken: list[int] = field(default_factory=list)                         # 已经开掉的道具格子
    forced: tuple[int, str, list[str]] | None = None   # 点开后关不掉、必须当场选的道具面板:(备战席几号, 道具名, 选项)
    sold: list[str] = field(default_factory=list)                          # 卖掉的角色名(清掉他的装备记录)
    ready_image: object = None   # 点出战前(商店已收起)截的画面:出战时的站位、金币按它读
    timings: list[list] = field(default_factory=list)   # 每个操作的用时 [类型, 秒]

    def lineup(self) -> str:
        if self.occupied is None:
            return ""
        zones = {"front": "前台", "back": "后台"}
        return ";".join(f"{label} " + "、".join(n for (z, _), n in sorted(self.occupied.items()) if z == zone)
                        for zone, label in zones.items())


def full(deployed: str | None) -> bool:
    """「已上场/上限」两个数相等。读不出时当作没满(不拦)。"""
    m = re.fullmatch(r"(\d+)/(\d+)", deployed or "")
    return bool(m) and int(m.group(1)) >= int(m.group(2))


def shift(deployed: str, delta: int) -> str:
    m = re.fullmatch(r"(\d+)/(\d+)", deployed)
    return f"{max(0, int(m.group(1)) + delta)}/{m.group(2)}" if m else deployed


def raise_cap(deployed: str, delta: int) -> str:
    """「已上场/上限」的上限加 delta(升级)。"""
    m = re.fullmatch(r"(\d+)/(\d+)", deployed)
    return f"{m.group(1)}/{int(m.group(2)) + delta}" if m else deployed


def _triggers_star_up(before: int, added: int) -> bool:
    """买进 added 张一星的量(普通卡 1、商店二星卡 3)后是否会触发升星合成动画。
    普通卡跨过 3 的倍数(2→3、5→6、8→9)会合成;商店直接买到的二星卡本身就是 2 星,只有跨过 9 的倍数才合三星。"""
    step = 9 if added >= 3 else 3
    return before // step < (before + added) // step


class PrepareExecutor:
    def __init__(self, device, ocr: Ocr, *, raw: Callable[[Action, list[TextBox]], str],
                 sleep: Callable[[float], None] | None = None, equipment: EquipmentReader | None = None,
                 before_ready: Callable[[], str | None] | None = None, capture: Callable | None = None,
                 open_crystals: Callable[[], str] | None = None,
                 on_shop_closed: Callable[[object, list[TextBox]], None] | None = None,
                 clock: Callable[[], float] | None = None):
        self.device = device
        self.ocr = ocr
        self.equipment = equipment
        self.raw = raw            # 坐标类操作(click / drag / key ……)交回 Runner 执行
        self.before_ready = before_ready   # 点出战前(商店已收起)先做的事;返回说明时不出战,让模型先看新局面
        self.open_crystals = open_crystals
        self.on_shop_closed = on_shop_closed   # 商店收起、画面无遮挡时通知 Runner(缓存道具栏与 HUD)
        self.sleep = sleep or (lambda s: time.sleep(s))
        self.clock = clock or time.monotonic
        self.capture = capture or (lambda: self.device.grab())
        self.exp_price: int | None = None   # 买一次经验实际扣的金币(按回执学下来;常态 4,投资策略可能改变)
        self.phases = None        # Runner 的分阶段计时,有就把每个操作记成「act:<类型>」阶段
        self.before_deploy: Callable[[], str | None] | None = None   # 点出战前问 Runner:预约了出战前停止就返回说明、不点
        # 做下一个操作之前问 Runner:暂停了就停在里面;继续后画面变了返回说明,剩下的操作不做
        self.hold: Callable[[list[TextBox] | None], str | None] | None = None
        self.shop = False         # 商店是否展开:看得出来时以画面为准,被遮住时沿用上次的判断
        self.frame = None         # 最近一次截图
        self.counts: dict[str, int] | None = None   # 前台、后台的格子数(Runner 识别阵容时更新)
        self.deployed: str | None = None            # 「已上场/上限」,如 5/6(Runner 读 HUD 时更新)
        self.deployed_stale: bool = False           # 本轮没从画面读到上场人数时标为过期,不用旧缓存拦上场
        self.level: int | None = None               # 当前等级(Runner 读 HUD / buy_exp 时更新;roll 按等级定默认的高费停)
        self.node: str | None = None                # 当前节点(Runner 每步更新)
        # 少人出战由模型决定:节点 → 告诉模型「人数未达上限」时的上场人数;模型看着这个人数又发出战才确认
        self.understaffed: dict[str, str | None] = {}
        self.short_ok: str | None = None            # 已按模型的决定点了确认的节点(确认没点下去时主循环补点)
        self.roster: Callable[[], dict[str, set[int]]] | None = None   # 角色名 → 费用(Runner 给;roll 认牌、算二星)
        self.positions: Callable[[], dict[str, str]] | None = None     # 角色键 → 前台/后台/前后台(move 站错位置提醒)
        self.guide_roles: Callable[[], set[str]] | None = None         # 已挂攻略的最终阵容角色名(roll 缺卡刹车用)
        # 模型给编号时看到的装备栏(Runner 每轮识别时给);程序自己合成、装备后跟着改。拿武装箱、卖掉带装备的角色、
        # 用拆装扳手都会把装备拿进或放回装备栏、整栏重排,模型的编号就不对了(2026-11-21 那局 1-9 把轮滑鞋误装给了花火)
        self.bag_seen: list[str | None] | None = None
        self.book = None          # EquipmentBook(Runner 给):按成品名找材料、合成后认不出时按配方推断成品
        # 合成出来但图标认不出的装备,按配方推断的名字(装备栏里认不出的格子按顺序对上;件数对不上就不用)
        self.unknown_names: list[str] = []
        self.aha: aha_view.AhaCard | None = None   # 阿哈详情卡(装备格):整局读一次,交给阿哈合成后按确认框更新
        self.aha_stale = False    # 阿哈的装备可能被别的东西改了(道具拖到阿哈面板上、选了投资策略):Runner 下一步重读
        # (羁绊, 场上的角色名) → 这个羁绊已经凑到的各档(Runner 按知识库给)。POPUP_TRAITS 第一次凑到某档会弹窗,
        # 这局已经凑到过的档不再等
        self.trait_tiers: Callable[[str, list[str]], set[int]] | None = None
        self.tiers_seen: dict[str, set[int]] = {}

    def _wrong_zone_note(self, *pairs: tuple[str | None, str | None]) -> str:
        """move 完成后检查是否有前台角色被放到后台(后台角色可以站前台,不提醒)。"""
        if self.positions is None:
            return ""
        pos_map = self.positions()
        if not pos_map:
            return ""
        notes = []
        for who, zone in pairs:
            if not who or zone != "back":
                continue
            pos = pos_map.get(re.sub(r"[·•・]", "·", who), "") or pos_map.get(who, "")
            if pos == "前台":
                notes.append(f"{who}是前台角色,放后台不行动、所有技能失效")
        return ";".join(notes)

    def _popup_new(self, occupied: dict[tuple[str, int], str] | None) -> bool:
        """按场上的人算 POPUP_TRAITS 各羁绊凑到的档;有这局第一次凑到的档(会晚一点弹窗)返回 True。星徽加入的人不算。"""
        if occupied is None or self.trait_tiers is None:
            return False
        names = [name for (zone, _), name in occupied.items() if zone != "bench"]
        new = False
        for trait in POPUP_TRAITS:
            tiers = self.trait_tiers(trait, names)
            seen = self.tiers_seen.setdefault(trait, set())
            new = new or bool(tiers - seen)
            seen |= tiers
        return new

    def _look(self) -> list[TextBox]:
        """等画面静止后整屏识别:结果说不准的操作(模型按坐标点的、等待)之后用。"""
        self.frame = self.capture()
        return self.ocr(self.frame.image)

    def _park(self) -> None:
        move = getattr(self.device, "move", None)
        if move is not None:
            move(*REST)

    def _grab(self):
        """直接截一张,不等画面静止(看回执时靠多看几眼,而不是先等动画放完)。"""
        self.frame = self.device.grab()
        return self.frame

    def _glance(self) -> list[TextBox]:
        """直接截一张并整屏识别。"""
        return self.ocr(self._grab().image)

    def _until(self, done: Callable[[list[TextBox] | None], bool], *, tries: int,
               read: bool = True) -> tuple[list[TextBox] | None, bool]:
        """操作之后每隔 POLL 秒看一眼,done 为真就返回(这一眼的界面文字, True);看满 tries 眼还没等到,
        返回(最后一眼, False),由调用方照原来的方式核对。read=False 时不做文字识别(只看像素,
        done 收到 None,用 self.frame 判断),一眼只要几毫秒。"""
        boxes = None
        for _ in range(tries):
            self.sleep(POLL)
            if read:
                boxes = self._glance()
            else:
                self._grab()
            if done(boxes):
                return boxes, True
        return boxes, False

    def shop_now(self, boxes: list[TextBox] | None) -> bool:
        if boxes is None:
            return self.shop          # 只看了像素、没识别文字:沿用上次的判断
        state = shop_state(boxes)
        if state is not None:
            self.shop = state
        return self.shop

    def _click(self, out: PrepareResult, x: float, y: float) -> None:
        self.device.click(x, y)
        out.marks.append({"type": "click", "x": x, "y": y})

    def _level(self) -> int | None:
        """左下「购买经验」上的等级,商店展开时也读得到(读不出返回 None)。"""
        try:
            return read_level(self._grab().image, self.ocr)
        except UserInterrupt:
            raise
        except Exception:  # noqa: BLE001 - 读等级只是为了跟上上场上限,失败就当拿不准
            return None

    def _after_level_up(self, before: int | None, after: int | None) -> str:
        """买经验后跟上上场上限(上限 = 等级 + 财富宝钻):升了几级上限就加几。读不出等级时上场人数拿不准,
        标成过期(None),之后不用它拦上场,改成上场后核对——原来缓存一直是升级前的数,模型的上场被程序自己拦下
        (2026-11-16 实机,模型在笔记里记下了这个问题)。"""
        if after is not None:
            self.level = after
        if before is None or after is None:
            self.deployed = None
            self.deployed_stale = True
            return ""
        if after > before:
            if self.deployed:
                self.deployed = raise_cap(self.deployed, after - before)
            return f":升到 {after} 级" + (f",上场 {self.deployed}" if self.deployed else "")
        return f":现在 {after} 级"

    def _popup(self, boxes: list[TextBox] | None = None, *,
               tries: int = POPUP_TRIES) -> tuple[list[TextBox] | None, str | None]:
        """画面上有没有盖着备战的弹窗(POPUPS):给了 boxes 先看它,再看 tries 眼。返回(最后一眼的文字, 界面名或 None)。"""
        if boxes is not None and classify(boxes) in POPUPS:
            return boxes, classify(boxes)
        if tries <= 0:
            return boxes, None
        seen, hit = self._until(lambda b: classify(b) in POPUPS, tries=tries)
        return seen, (classify(seen) if hit else None)

    def _wait_ready(self) -> tuple[list[TextBox] | None, bool]:
        """点了出战以后:弹出「人数未达上限」或别的弹窗,或者左上角的「备战阶段」连续两眼都不见了(进了战斗或别的界面)就返回。
        原来固定等 1 秒再等画面静止;弹窗出来时背景变暗,只看一眼「备战阶段」没了不算数。
        返回(最后一眼的文字, 是否等到了)。正常出战后备战画面还会残留几秒,所以按时间等满 READY_WAIT 才算没出战;
        挂着「备战席已满」时一定开不了战,看满 READY_TRIES 眼就停。"""
        boxes, gone = None, 0
        deadline = time.monotonic() + READY_WAIT
        for n in range(READY_MAX_TRIES):
            self.sleep(POLL)
            boxes = self._glance()
            if find(boxes, UNDERSTAFFED) is not None or classify(boxes) in POPUPS:
                return boxes, True
            gone = gone + 1 if find(boxes, "备战阶段", region=PREP_BANNER) is None else 0
            if gone >= 2:
                return boxes, True
            if n + 1 >= READY_TRIES and (find(boxes, BENCH_FULL) is not None or time.monotonic() >= deadline):
                break
        return boxes, False

    def answer_understaffed(self, out: PrepareResult, boxes: list[TextBox]) -> str | None:
        """点出战后弹出「可出战角色人数未达上限,是否确认出战?」时怎么答(设计文档 7.3)。少不少人出战由模型决定:
        这个节点告诉过模型、而且上场人数和告诉它时一样(它看着这个人数又发了出战),才点「确认」,返回 None;
        第一次弹、或者人数变了(比如模型想补人没补上),点「取消」,返回给模型的说明。点完核对框关了没有。
        都不勾「本局不再提示」——原来勾上后,之后少上人游戏就不再提醒。没弹这个框返回 None。"""
        if find(boxes, UNDERSTAFFED) is None:
            return None
        node = self.node or ""
        if node in self.understaffed and self.understaffed[node] == self.deployed:
            self.short_ok = node
            if self._answer_dialog(out, boxes, "确认", UNDERSTAFFED_CONFIRM):
                return None
            return "点了「确认」,但「人数未达上限」的提示框还在,没出战成,以截图为准"
        self.understaffed[node] = self.deployed
        if not self._answer_dialog(out, boxes, "取消", UNDERSTAFFED_CANCEL):
            return "没有出战:游戏提示「可出战角色人数未达上限」,点了「取消」但提示框还在,以截图为准"
        return understaffed_note(self.deployed)

    def _answer_dialog(self, out: PrepareResult, boxes: list[TextBox], word: str,
                       fallback: tuple[float, float]) -> bool:
        """点「人数未达上限」框上的按钮,点完看框关了没有,最多点 3 次。按钮字还没读到(弹出动画没放完)
        先等一等,还读不到就点实测位置。"""
        pattern = f"^{word}$"
        for _ in range(3):
            if find(boxes or [], pattern) is None:
                boxes, _ = self._until(lambda b: find(b, pattern) is not None, tries=4)
            button = find(boxes or [], pattern)
            self._click(out, *((float(button.x), float(button.y)) if button is not None else fallback))
            boxes, gone = self._until(lambda b: find(b, UNDERSTAFFED) is None, tries=6)
            if gone:
                return True
        return False

    def set_shop(self, out: PrepareResult, boxes: list[TextBox], want_open: bool) -> list[TextBox]:
        """打开或收起商店,等动画结束(展开时等卡片名字连续两次读到一样)。

        点哪里:打开点右下按钮;关闭先点右下「收起」,还关不掉就点棋盘中间空白——trail-cli 关商店就是点
        棋盘中间 (0.5, 0.55),不依赖按钮位置。每步都重新读界面确认,不靠上一轮的猜测。
        """
        if shop_state(boxes) is want_open:
            self.shop = want_open
            return boxes
        points = (SHOP_BUTTON,) if want_open else (SHOP_BUTTON, BOARD_BLANK)
        for point in points:
            self._click(out, *point)
            last, prev, closed, opened = None, None, 0, 0
            for i in range(SHOP_TRIES):
                self.sleep(POLL)
                boxes = self._glance()
                image, prev = prev, self.frame.image
                state = shop_state(boxes)
                if state is None:
                    closed = opened = 0
                    continue                     # 一时看不出开合(动画中),再看一眼
                if state is not want_open:
                    closed = opened = 0
                    if i >= 4:
                        break                    # 点出了反效果(比如收起时点到了商店),别在同一个点上反复等
                    continue                     # 刚点完画面还没动,前几眼看到的还是原样
                if not want_open:
                    closed += 1
                    # 右下按钮文字会先变成「商店」,顶部商店面板还在滑出动画中途(挡着道具栏第 3 格):等画面静止再返回
                    if (closed >= 2 and image is not None and frame_diff(image, prev) < STILL) or closed >= 4:
                        self.shop = False
                        if self.frame is not None and self.on_shop_closed is not None:
                            self.on_shop_closed(self.frame.image, boxes)
                        return boxes
                    continue
                cards = read_shop(boxes)
                opened = opened + 1 if cards == last else 1
                still = image is not None and frame_diff(image, prev) < STILL
                # 展开要等卡片读稳且面板滑完(2026-12-11 那局 1-6 第 46 步:滑入中途文字已进 SHOP_NAME_Y,
                # 只比名字一样会截到半开面板挡住血量和前排);有局部光效卡住静止时最多等 4 眼
                if cards == last and (still or (any(n for _, n, _ in cards) and opened >= 4)):
                    self.shop = True
                    return boxes
                last = cards
        self.shop_now(boxes)
        return boxes

    def _close_shop(self, out: PrepareResult, boxes: list[TextBox] | None) -> list[TextBox] | None:
        """商店开着就先收起(拖动角色、装备、道具前调用);已经收起时不动画面也不额外识别。"""
        if not self.shop_now(boxes):
            return boxes
        return self.set_shop(out, boxes if boxes is not None else self._glance(), False)

    def _refresh(self, out: PrepareResult, boxes: list[TextBox], text: str) -> str:
        """点商店右侧的「刷新」按钮,再核对 5 张卡真的换了。

        原来按 D 键(2026-11-16 实机两局按了都没反应:金币和卡片跟刷新前一样,模型因此以为刷新不可用,
        整局没再搜过牌)。M7A 的做法是直接点「刷新」;点完再读一遍商店,没变就把界面提示(金币不足等)
        和刷新价一起报回去,不让模型以为自己刷新过了。
        """
        before = read_shop(boxes)
        gold = self._gold()
        button = find(boxes, "^刷新$", region=REFRESH_REGION)
        if button is not None:
            self._click(out, float(button.x), float(button.y))
        else:
            self.device.key("d")          # 认不出按钮时退回快捷键
        boxes = self._wait_refresh(before, gold)
        after = read_shop(boxes)
        if after != before:
            return f"{text}(停下来看新商店)"
        hint = find(boxes, NO_MONEY)
        price = find(boxes, r"^\d{1,2}$", region=REFRESH_PRICE_REGION)
        why = (f"界面提示「{hint.text}」" if hint is not None
               else f"刷新价 {price.text} 金币,可能不够" if price is not None else "可能金币不足")
        return (f"刷新没有生效:金币和商店都没变(还是 {format_shop(after)})——{why}。"
                "不要反复点刷新,先看现有卡片怎么用")

    def _wait_refresh(self, before: list, gold: int | None) -> list[TextBox]:
        """点了刷新以后看到新的五张卡读稳(连续两眼一样)为止;商店被收起、提示金币不足也停。
        五张碰巧和刷新前一样时看金币有没有扣。原来固定等 1 秒再等画面静止。
        「收起」要连着两眼都读成「商店」才算收起:2026-12-06 那局 2-5 买花火升星后点第 3 次(免费)刷新,
        报「商店被收起了」、刷新 2 次,下一张截图商店却开着、3 次免费刷新都用掉了(推断是升星动画时一眼误读)。"""
        last = None
        folded = 0

        def done(boxes) -> bool:
            nonlocal last, folded
            if find(boxes, NO_MONEY) is not None:
                return True
            folded = folded + 1 if shop_state(boxes) is False else 0
            if folded >= 2:
                return True
            if folded:
                return False
            cards, prev = read_shop(boxes), last
            last = cards
            now = self._gold()
            changed = cards != before or (gold is not None and now is not None and now < gold)
            return changed and cards == prev and any(n for _, n, _ in cards)

        boxes, _ = self._until(done, tries=REFRESH_TRIES)
        return boxes

    def _buy_slot(self, out: PrepareResult, slot: int, boxes: list[TextBox]) -> tuple[str | None, list[TextBox]]:
        """点商店第 slot 格买卡并核对,返回(没买成的原因或 None, 最新的界面文字)。boxes 要是眼前这一帧(金币按它读)。

        商店还开着就看这一格的名字变没变;点完商店被收起时名字读不到,改看金币有没有扣——2026-11-19 那局
        1-6、1-7、2-2 三次点卡后商店收起、金币没变,原来按「名字读不到」算成买到了,模型下一轮看金币才发现。
        收起了又没扣钱,就重新打开商店,这一格还是同一张卡时再点一次。"""
        name = read_shop(boxes)[slot - 1][1]
        for attempt in range(2):
            gold = self._gold()
            self._click(out, SHOP_X[slot - 1], SHOP_CARD_Y)

            def done(b) -> bool:
                # 回执:这一格换了(买走了)、商店被收起、金币变了,或者界面提示买不了
                if shop_state(b) is False or find(b, NO_MONEY) is not None or find(b, "备战席已满") is not None:
                    return True
                if name:
                    return read_shop(b)[slot - 1][1] != name
                now = self._gold()
                return gold is not None and now is not None and now != gold

            boxes, _ = self._until(done, tries=BUY_TRIES)
            now = self._gold()
            paid = None if gold is None or now is None else now < gold
            if shop_state(boxes) is not False:
                if name:
                    changed = read_shop(boxes)[slot - 1][1] != name
                    if changed:
                        return None, boxes
                    if find(boxes, BENCH_FULL) is not None:
                        return "买不进:备战席满了(游戏提示「备战席已满」),先出售或上场腾出位置", boxes
                    return "买不进,可能金币不够或备战席满了", boxes
                if paid is False:
                    return "这一格没认出角色,点了以后金币没变,没买到", boxes
                return None, boxes                     # 认不出名字时按金币核对,金币也读不出就不下结论
            if paid:
                return None, boxes                     # 买到了,只是商店跟着收起了
            if attempt:
                break
            boxes = self.set_shop(out, boxes, True)
            if not self.shop or read_shop(boxes)[slot - 1][1] != name:
                break
        return "点卡以后商店被收起了,金币没扣,没买到", boxes

    # ---------------------------------------------------------------- D 牌

    def _gear(self) -> set[str]:
        """知识库里的装备名(商店里出现的装备卡都是阿哈装备)。"""
        return set(self.book.by_name) if self.book is not None else set()

    def _gold(self) -> int | None:
        try:
            return read_gold(self.frame.image, self.ocr) if self.frame is not None else None
        except Exception:  # noqa: BLE001 - 读不出金币就按花掉的算
            return None

    def _below_keep(self, keep: int | None, price: int | None, what: str) -> str | None:
        """模型给了保底金币(keep_gold)时,这一步做完金币会低于它就返回原因;价格或金币读不出来也不做。"""
        if keep is None:
            return None
        gold = self._gold()
        if price is None or gold is None:
            return f"设了保底 {keep} 金,但{what if price is None else '金币'}没读出来"
        if gold - price < keep:
            return f"做完剩 {gold - price} 金,低于保底 {keep} 金"
        return None

    @staticmethod
    def _refresh_cost(boxes: list[TextBox] | None) -> tuple[int | None, int]:
        """刷新要花多少金币:(读到的价格,免费为 0、读不出为 None;按它估的价格,读不出按 2)。"""
        if boxes is not None and find(boxes, "免费刷新", region=REFRESH_REGION) is not None:
            return 0, 0
        box = find(boxes or [], r"^\d{1,2}$", region=REFRESH_PRICE_REGION)
        price = int(box.text) if box is not None else None
        return price, 2 if price is None else price

    def _buy_exp(self, a: Action, text: str) -> tuple[str, bool]:
        """买经验:times 次,或连着买到 level 级;给了保底金币(keep_gold)时每次买前看金币够不够。
        没给 level 和 keep_gold 时照原来按 F 键 times 次。返回(结果说明, 有没有按要求做完)。
        要核对时每按一次等金币扣了再按下一次(没扣就是买不了:金币不够或已满级),经验价格按扣的钱学下来,
        常态 4 金(规则卡),投资策略可能改变。"""
        before = self._level()
        if a.level is None and a.keep_gold is None:
            for _ in range(a.times or 1):
                self.device.key("f")
                self.sleep(0.3)
            self.sleep(0.8)   # 升级有动画,紧接着点商店会点不上(2026-11-14 实机)
            return text + self._after_level_up(before, self._level()), True
        if a.level is not None and before is not None and before >= a.level:
            return f"{text}:已经 {before} 级,没有买", True
        level, bought, spent, why = before, 0, 0, ""
        exp = self._exp(before) if a.level is not None else None
        for _ in range(a.times or EXP_MAX_PRESSES):
            gold = self._gold()
            cost = self.exp_price or EXP_PRICE
            if a.keep_gold is not None and (gold is None or gold - cost < a.keep_gold):
                why = ("金币没读出来,设了保底就不买" if gold is None
                       else f"再买一次(约 {cost} 金)就低于保底 {a.keep_gold} 金")
                break
            self.device.key("f")

            def paid(_boxes) -> bool:
                now = self._gold()
                return gold is not None and now is not None and now < gold

            _, ok = self._until(paid, tries=EXP_TRIES, read=False)
            now = self._gold()
            if not ok or gold is None or now is None:
                why = "按了以后金币没变,没买上(可能金币不够或已满级)"
                break
            bought += 1
            if gold - now <= EXP_PRICE_MAX:
                spent += gold - now
                self.exp_price = gold - now
            else:      # 金币读错了一次(2026-12-18 那局 1-7 买 5 次报「花 35 金」):不学这个价,按原价记
                spent += cost
            if a.level is not None:
                level, exp = self._level_after_press(level, exp)
                if level is not None and level >= a.level:
                    break
        self.sleep(0.8)   # 升级有动画,紧接着点商店会点不上(2026-11-14 实机)
        after = self._level()
        if a.level is not None and level is not None and (after is None or after < level):
            for _ in range(EXP_TRIES):      # 经验条显示升了级,等级数字可能还没跟上
                self.sleep(POLL)
                after = self._level() or after
                if after is not None and after >= level:
                    break
        done = not why and (a.level is None or (after is not None and after >= a.level))
        if a.level is not None and not why and not done:
            why = f"买了 {bought} 次还没到 {a.level} 级" if after is not None else "等级没读出来,不知道到没到"
        head = f"{text}:买了 {bought} 次,花 {spent} 金" + (f",现在 {after} 级" if after is not None else "")
        return head + (f";{why}" if why else "") + self._after_level_up(before, after), done

    def _exp(self, level: int | None) -> tuple[int, int] | None:
        """左下的经验条(当前, 升级要的),读不出返回 None。"""
        m = re.fullmatch(r"(\d+)/(\d+)", read_exp(self._glance(), level) or "")
        return (int(m[1]), int(m[2])) if m else None

    def _level_after_press(self, level: int | None, exp: tuple[int, int] | None) -> tuple[int | None, tuple[int, int] | None]:
        """买了一次经验以后现在几级:按经验条判断(数变了;分母变了或数变小了就是升了级),经验条读不出时读等级。
        升级时等级数字要过一会儿才变,按完立刻读等级会读到旧的,又多买一次(2026-12-18 那局 1-7:
        5 级 4/20 买到 6 级要 4 次,买了 5 次)。"""
        if exp is not None and level is not None:
            for _ in range(EXP_TRIES):
                self.sleep(POLL)
                now = self._exp(level)
                if now is not None and now != exp:
                    if now[1] != exp[1] or now[0] < exp[0]:
                        level += 1
                    return level, now
        self.sleep(LEVEL_WAIT)
        return self._level() or level, None

    def _shop_cards(self, boxes: list[TextBox], *, names: bool = True) -> list[tuple[int, str | None, int | None]]:
        """商店五张卡(名字、价格):名字认不出时重读(names=False 时不重读),价格漏检时按金币图标补读、按费用纠正,
        和交给模型的商店一样。"""
        cards = read_shop(boxes)
        known = ({_dots(n) for n in self.roster()} | {"开拓者"} | self._gear()) if self.roster and names else set()
        if self.frame is not None and known and any(n and _dots(n) not in known and not aha_card(n) for _, n, _ in cards):
            cards = reread_names(self.frame.image, cards, self.ocr, known)
        if self.frame is not None and any(n and p is None for _, n, p in cards):
            prices = read_prices(self.frame.image, self.ocr)
            cards = [(i, n, p if p is not None else (prices.get(i) if n else None)) for i, n, p in cards]
        return check_prices(cards, self.roster()) if self.roster else cards

    def _wait_buy(self, until: float) -> float:
        """如果刚买卡 / 升星的动画还没放完,补睡剩下的时间,返回归零后的截止时间。"""
        if until > 0:
            rem = until - self.clock()
            if rem > 0:
                self.sleep(rem)
        return 0.0

    @staticmethod
    def _roll_brakes(cards: list[tuple[int, str | None, int | None]], *, norm_targets: dict,
                     have: Counter, norm_costs: dict[str, set[int]], guide_missing: set[str],
                     min_cost: int | None) -> list[str]:
        """刷新后的新商店检查值得停下来交给模型看一眼的卡(只停不买)。min_cost 为 None 时不按费用停。"""
        hits: list[str] = []
        seen: set[str] = set()
        for _, name, price in cards:
            if not name:
                continue
            k = _dots(name)
            if k in norm_targets or k in seen:
                continue
            reasons: list[str] = []
            if have[k] % 3 == 2:
                reasons.append(f"再买1张升{2 if have[k] < 6 else 3}星")
            cs = norm_costs.get(k)
            cost = min(cs) if cs else (price if price is not None and price <= 5 else None)
            if min_cost is not None and cost is not None and cost >= min_cost:
                reasons.append(f"{cost}费")
            if k in guide_missing and have[k] == 0:
                reasons.append("攻略最终阵容缺卡")
            if reasons:
                seen.add(k)
                hits.append(f"{name}({'、'.join(reasons)})")
        return hits

    def _roll(self, out: PrepareResult, a: Action, boxes: list[TextBox],
              board: list[Slot] | None, *, copies: Counter | None = None,
              wait_until: float = 0.0) -> tuple[str, list[TextBox]]:
        """D 牌(维护者 2026-11-18 要求:极端时要刷十几二十次,一次刷新一轮决策不合理):反复「买下商店里的目标 → 刷新」,
        目标达成、刷出值得停的卡(差 1 张升星 / 攻略缺卡 / 7 级及以下 4 费+、8 级 5 费、9 级起不按费用,stop_min_cost 可改、填 0 不按费用停)、
        到刷新上限、再花钱就低于保底金币、买不进、刷新没生效都会停。场上 + 备战席已有的按一星的量算
        (二星 3 张、三星 9 张),商店里按价格判断出的二星卡算 3 张。
        不做开刷前的概率估算(维护者 2026-12-06):投资环境、策略、主角光环都会改商店概率,程序按固定表算容易算错,
        刷不刷得出由模型自己判断(设计文档 6.4)。"""
        text = action_text(a)
        costs = self.roster() if self.roster else {}
        norm_costs = {_dots(n): cs for n, cs in costs.items()}
        guide_missing = {_dots(n) for n in (self.guide_roles() if self.guide_roles else set())}
        targets, notes = roll_targets(a.targets or [], costs) if a.targets else ({}, [])
        have: Counter = Counter()
        if copies is not None:
            for n, c in copies.items():
                have[_dots(n)] += c
        else:
            for slot in board or []:
                if slot.name:
                    have[_dots(slot.name)] += 3 ** (max(slot.stars, 1) - 1)
        head = f"{text}:" + "".join(f"{n};" for n in notes)
        if not targets and not a.stop_min_cost:
            self._wait_buy(wait_until)
            return head + "没有可找的目标", boxes
        # 按眼前这一帧判断商店开没开:前面做过装备、合成或关过开拓商店,手里那一帧可能已经旧了
        # (2026-11-20 那局 1-7、1-9 两次以为商店开着就直接按 D,一次没刷就停在「商店被收起了」)
        boxes = self.set_shop(out, self._glance(), True)
        if not self.shop:
            self._wait_buy(wait_until)
            return f"{head}商店没有打开", boxes
        norm_targets = {_dots(n): t for n, t in targets.items()}
        display = {_dots(n): n for n in targets}
        bought: Counter = Counter()

        def done(k: str) -> bool:
            t = norm_targets[k]
            return bought[k] >= t.count if t.count else have[k] >= 3 ** (t.stars - 1)

        def finished() -> bool:
            if not norm_targets:
                return False
            states = [done(k) for k in norm_targets]
            return any(states) if a.until == "any" else all(states)

        keep = a.keep_gold or 0
        limit = min(a.max_refresh or ROLL_REFRESHES, ROLL_MAX)
        # 按费用停:模型填了按它(0 是不按费用停);没填按等级,9、10 级几乎每次刷新都出高费,不按费用停
        min_cost = a.stop_min_cost or None
        if a.stop_min_cost is None:
            level = self.level if self.level is not None else self._level()
            min_cost = None if level is not None and level >= 9 else 4 if level is not None and level <= 7 else 5
        gold = self._gold()
        refreshes = spent = 0
        refreshed = False
        reason = ""
        while not reason:
            cards = self._shop_cards(boxes)
            for slot, name, price in cards:
                if finished():
                    break
                if not name:
                    continue
                k = _dots(name)
                if k not in norm_targets or done(k):
                    continue
                if gold is not None and price is not None and gold - price < keep:
                    reason = f"买{name}要 {price} 金,买了就低于保底 {keep} 金"
                    break
                why, boxes = self._buy_slot(out, slot, boxes)
                if why:
                    reason = f"{name}{why}"
                    break
                added = 3 if two_star(name, price, norm_costs) else 1
                merged = _triggers_star_up(have[k], added)
                bought[k] += 1
                display.setdefault(k, name)
                have[k] += added
                wait_until = max(wait_until, self.clock() + (STAR_UP_WAIT if merged else BUY_LAND_WAIT))
                spent += price or 0
                now = self._gold()
                gold = now if now is not None else (gold - (price or 0) if gold is not None else None)
            if reason:
                break
            if finished():
                reason = "目标达成"
                break
            # 刷中智能刹车只在刷新后的新商店触发(当前商店模型已看过,避免不买再续 roll 死循环)
            if refreshed:
                # 买走的都是目标,刹车本来就跳过目标,直接用这一轮开头读到的商店,不再重读一遍
                gear = self._gear()          # 阿哈装备、阿哈小道具的价格不是费用,不按费用停
                hits = self._roll_brakes([c for c in cards if not aha_card(c[1], gear)], norm_targets=norm_targets,
                                         have=have, norm_costs=norm_costs, guide_missing=guide_missing,
                                         min_cost=min_cost)
                if hits:
                    reason = "刷出值得看的卡(" + "、".join(hits) + "),停下来给你看"
                    break
            if refreshes >= limit:
                reason = f"刷新到了 {limit} 次的上限"
                break
            cost = self._refresh_cost(boxes)[1]
            if gold is not None and gold - cost < keep:
                reason = f"再刷新(要 {cost} 金)就低于保底 {keep} 金"
                break
            before = read_shop(boxes)
            button = find(boxes, "刷新$", region=REFRESH_REGION)
            if button is not None:
                self._click(out, float(button.x), float(button.y))
            else:
                self.device.key("d")
            boxes = self._wait_refresh(before, gold)
            now = self._gold()
            paid = now is not None and gold is not None and now < gold   # 五张碰巧一样时看金币有没有扣
            if shop_state(boxes) is False:
                # 扣了钱说明这次刷新生效了,也要算上;免费刷新看不出,如实说
                if paid:
                    refreshes += 1
                    spent += gold - now
                    gold = now
                reason = "商店被收起了(界面可能变了)" + ("" if paid else ",最后一次刷新有没有生效看不出")
                break
            if read_shop(boxes) == before and not paid:
                hint = find(boxes, NO_MONEY)
                reason = "刷新没有生效" + (f"(界面提示「{hint.text}」)" if hint is not None else "(可能金币不够)")
                break
            refreshes += 1
            refreshed = True
            spent += cost
            gold = now if now is not None else (gold - cost if gold is not None else None)
        self._wait_buy(wait_until)
        got = "、".join(f"{display.get(k, k)}×{c}" for k, c in bought.items()) or "没买到目标"
        status = "、".join(f"{display.get(k, k)} 买了 {bought[k]}/{t.count} 张" if t.count
                           else f"{display.get(k, k)} 现有一星的量 {have[k]} 张"
                           for k, t in norm_targets.items())
        tail = f";{status}" if status else ""
        return (f"{head}刷新 {refreshes} 次,花了 {spent} 金,买到 {got};停下:{reason};"
                f"现在金币 {gold if gold is not None else '读不出'}{tail}"), boxes

    def _drag_slot(self, out: PrepareResult, src: tuple[str, int], dst: tuple[str, int],
                   boxes: list[TextBox] | None) -> tuple[str | None, list[TextBox] | None]:
        """把 src 格的角色拖到 dst 格,再看一眼:被游戏拒绝(界面中间的提示)或目标格还是空的就算没成功。
        拖动前先收起商店(棋盘不缩小也不遮挡),按最新画面换算坐标,没成功再试一次。返回(失败原因或 None, 最新的界面文字)。"""
        for _ in range(2):
            boxes = self._close_shop(out, boxes)
            shop = self.shop_now(boxes)
            layout = {(s.zone, s.index): s for s in slots(shop, self.counts)}
            p, q = layout[src], layout[dst]
            before = self._grab().image
            was = occupied_slots(before, shop, self.counts)
            self.device.drag(p.x, p.y, q.x, q.y, duration=0.6)
            self._park()
            out.marks.append({"type": "drag", "x": p.x, "y": p.y, "x2": q.x, "y2": q.y})

            def landed(_) -> bool:
                # 回执只看像素(几毫秒一眼):目标格原来空着、现在有卡,或者原来有卡、现在卡面换了(换位)
                filled = occupied_slots(self.frame.image, shop, self.counts)
                if filled is None or was is None:
                    return False
                return dst in filled and (dst not in was or bool(slot_changed(before, self.frame.image, dst, shop,
                                                                                self.counts)))

            _, ok = self._until(landed, tries=MOVE_TRIES, read=False)
            if ok:
                return None, None          # 界面文字这一步没读,后面要用时再看
            boxes = self._glance()
            refused = find(boxes, REFUSED)
            if refused is not None:
                return f"界面提示「{refused.text}」", boxes
            filled = occupied_slots(self.frame.image, self.shop_now(boxes), self.counts)
            if filled is None or dst in filled:
                return None, boxes
        return f"拖完以后{slot_text(dst[0], dst[1] + 1)}还是空的", boxes

    def run(self, actions: list[Action], boxes: list[TextBox], board: list[Slot] | None, *,
            final: bool = False, progress=None) -> PrepareResult:
        """final:本备战阶段最后一次决策。progress:执行进度(orchestrator.current.Progress),每个操作开始、做完时更新。

        ready 和别的操作一起发时:前面全是程序能核对的操作(CHECKED)而且都成功了,就接着出战;有操作没成功,
        或者有点击、拖拽这类程序核对不了的操作,就先不出战,把实际局面交给模型(最后一次决策例外,前面都成功就出战)。
        原来一律「出战单独一轮」(2026-11-16 起:上场被游戏拒绝时程序照样报成功,模型按想象中的阵容出战),
        现在上场、买卖、装备都有核对,2026-11-19 那局单独出战的 21 轮大多可以省掉。"""
        out = PrepareResult()
        others = any(x.type not in ("wait", "ready") for x in actions)
        unchecked = any(x.type not in CHECKED | {"wait", "ready"} for x in actions)
        failed = False
        # 各格子里有没有角色,随移动、买卖更新;认不出阵容时为 None,不做检查
        occupied: dict[tuple[str, int], str] | None = None
        slot_copies: dict[tuple[str, int], int] = {}
        copies: Counter = Counter()
        if board is not None:
            occupied = {(s.zone, s.index): (s.name or "认不出的角色") for s in board if not s.empty}
            for s in board:
                if not s.empty:
                    n = 3 ** (max(s.stars, 1) - 1)
                    slot_copies[(s.zone, s.index)] = n
                    if s.name:
                        copies[_dots(s.name)] += n
        decision_shop = self.shop_now(boxes)
        given = boxes             # 模型决策时的那一帧;执行中还拿着它的话,说明画面已经旧了
        pending = [a.model_copy() for a in actions]
        watch = False             # 上一步上场 / 下场 / 卖了场上角色 / 装了星徽:可能弹出羁绊的选择框
        late = False              # 上一步让 POPUP_TRAITS 里的羁绊第一次凑到某档:它的弹窗要等得久一些
        self._popup_new(occupied)   # 开局时场上已经凑到的档:弹窗在之前就处理过了
        popped: str | None = None  # 已经报告过的弹窗
        last: str | None = None    # 最后执行(或停下)的是哪类操作
        star_up_until = 0.0        # 买卡触发升星合成后动画结束的时刻(供后续棋盘操作或回合收尾补等)
        running = -1               # 正在执行第几个操作(progress 用;队列不会中途插入,按弹出的个数算)
        mark = 0                   # 它的回执从 out.results 的哪一条开始
        while pending:
            if progress is not None and running >= 0:
                progress.end(running, out.results[mark:])
                running = -1
            why = self.hold(given if last is None else None) if self.hold is not None else None
            if why:
                out.results.append(why)
                out.observe = out.held = True
                break
            a = pending.pop(0)
            last = a.type
            text = action_text(a)
            if star_up_until > 0 and a.type in ("move", "sell", "equip", "drag"):
                star_up_until = self._wait_buy(star_up_until)
            if watch and a.type not in NOT_DRAG:
                # 拖人没拖上会自己报错,别的操作不会:执行前先看几眼有没有弹窗
                watch = False
                seen, popped = self._popup(tries=LATE_POPUP_TRIES if late else POPUP_TRIES)
                late = False
                if popped:
                    boxes = seen
                    out.results.append(POPUP_STOP.format(name=popup_name(popped)))
                    out.observe = True
                    break
            started = time.monotonic()
            if progress is not None:
                running, mark = len(actions) - len(pending) - 1, len(out.results)
                progress.start(running)
            if self.phases is not None:
                self.phases.begin("act:" + a.type)
            try:
                if a.type == "buy":
                    if boxes is given or boxes is None:
                        boxes = self._glance()   # 模型决策要十几秒,这期间商店可能已经收起,按眼前的画面买
                    boxes = self.set_shop(out, boxes, True)
                    if not self.shop:
                        out.results.append(f"{text}:商店没有打开")
                        out.observe = True
                        break
                    # 和交给模型的商店读法一样(整屏识别漏读价格时按金币图标补读、按费用核对);原来只用整屏识别,
                    # 模型看到「灵砂 1 金」,设了保底去买却报「价格没读出来」(2026-12-18 那局 1-2)
                    _, name, price = self._shop_cards(boxes, names=False)[a.slot - 1]
                    short = self._below_keep(a.keep_gold, price, "这一格的价格")
                    if short:
                        out.results.append(f"{text}" + (f"({name})" if name else "") + f":没买,{short}")
                        failed = True
                        continue
                    why, boxes = self._buy_slot(out, a.slot, boxes)
                    if why:
                        out.results.append(f"{text}" + (f"({name})" if name else "") + f":{why}")
                        failed = True
                        continue
                    if name is None:
                        out.results.append(f"{text}:这一格没认出角色(可能已经买走了)")
                        failed = True
                        continue
                    kind = aha_card(name, self._gear())
                    if kind == "阿哈装备":     # 进装备栏(按类别插进去,后面的编号顺移),不占备战席
                        out.results.append(f"{text}({name}):阿哈装备进了装备栏,交给阿哈用 equip 的 zone 写 aha")
                        continue
                    if kind:                   # 阿哈小道具(阿哈·简易武装箱等)放在备战席,不是角色
                        if occupied is not None:
                            free = [i for i in range(9) if ("bench", i) not in occupied]
                            if free:
                                occupied[("bench", free[0])] = f"{ITEM_PREFIX}({name})"
                        out.results.append(f"{text}({name}):阿哈小道具,放在备战席,点「开启」看选项")
                        continue
                    costs = self.roster() if self.roster else {}
                    added = 3 if two_star(name, price, costs) else 1
                    k = _dots(name)
                    if _triggers_star_up(copies[k], added):
                        star_up_until = max(star_up_until, self.clock() + STAR_UP_WAIT)
                    copies[k] += added
                    if occupied is not None:
                        free = [i for i in range(9) if ("bench", i) not in occupied]
                        if free:
                            occupied[("bench", free[0])] = name or "新买的角色"
                            slot_copies[("bench", free[0])] = added
                    out.results.append(f"{text}" + (f"({name})" if name else ""))
                elif a.type in ("open", "take") and (opened := read_panel(self._glance())) is not None:
                    # 道具的选择面板已经开着(聘用书打开后必须选完才能关):道具已经不在备战席上,直接在面板上选
                    title, options = opened
                    if a.type == "open":
                        out.results.append(f"{text}:{title}的选择面板开着,可选 {'、'.join(o.text for o in options)};"
                                           "必须选一个才能关闭,用 take 选")
                        continue
                    got = self.take(out, 0.0, 0.0, a.text or "", panel=opened)
                    out.results.append(f"{text}:{got}")
                    if got.startswith("拿到"):
                        out.taken.append(a.index)
                    out.observe = True        # 选出来的角色进了哪一格程序没跟踪:先把新局面交回去
                    break
                elif a.type in ("move", "sell", "open", "take"):
                    src = (a.zone, a.index - 1)
                    if occupied is not None and src not in occupied:
                        out.results.append(f"{text}:{slot_text(a.zone, a.index)}是空的")
                        failed = True
                        continue
                    if occupied is not None and occupied[src] in FIXED_UNITS and a.type in ("move", "sell"):
                        out.results.append(f"{text}:{slot_text(a.zone, a.index)}是{occupied[src]},固定在后台,不能拖动、不能出售")
                        failed = True
                        continue
                    is_item = occupied is not None and occupied[src].startswith(ITEM_PREFIX)
                    if a.type in ("move", "sell") and is_item:
                        out.results.append(f"{text}:{slot_text(a.zone, a.index)}是道具,不是角色,不能上场或出售")
                        failed = True
                        continue
                    if a.type in ("open", "take") and occupied is not None and not is_item:
                        out.results.append(f"{text}:{slot_text(a.zone, a.index)}不是可开启的道具")
                        failed = True
                        continue
                    layout = {(s.zone, s.index): s for s in slots(self.shop_now(boxes), self.counts)}
                    if src not in layout:
                        out.results.append(f"{text}:没有{slot_text(a.zone, a.index)}这个格子")
                        failed = True
                        continue
                    if a.type == "open":
                        seen = self.peek(out, layout[src].x, layout[src].y, a.index)
                        if out.forced is not None:
                            out.results.append(f"{text}:{seen[0]},可选 {'、'.join(seen[1])}"
                                               "(打开后必须选一个才能关闭,面板现在开着,用 take 选)")
                            break
                        out.results.append(f"{text}:" + (f"{seen[0]},可选 {'、'.join(seen[1])}(没选,道具留着)"
                                                         if seen else "没有打开选择面板"))
                        continue
                    if a.type == "take":
                        got = self.take(out, layout[src].x, layout[src].y, a.text or "")
                        out.results.append(f"{text}:{got}")
                        if got.startswith("拿到"):
                            out.taken.append(a.index)
                            if occupied is not None:
                                occupied.pop(src, None)
                        # 没拿成,或者从聘用书里选了角色(进了哪一格程序没跟踪):先把新局面交回去
                        out.observe = not got.startswith("拿到") or MUST_PICK in got
                        if out.observe:
                            break
                        continue
                    if a.type == "move":
                        dst = (a.to_zone, a.to_index - 1)
                        if dst not in layout:
                            out.results.append(f"{text}:没有{slot_text(a.to_zone, a.to_index)}这个格子")
                            failed = True
                            continue
                        if occupied is not None and occupied.get(dst) in FIXED_UNITS:
                            out.results.append(f"{text}:{slot_text(a.to_zone, a.to_index)}是{occupied[dst]},不能换位,换一个格子")
                            failed = True
                            continue
                        up = a.zone == "bench" and a.to_zone != "bench"
                        if up and occupied is not None and dst not in occupied and not self.deployed_stale and full(self.deployed):
                            out.results.append(f"{text}:上场已满({self.deployed}),先把场上的角色移回备战席或卖掉,"
                                               "或者升级")
                            failed = True
                            continue
                        problem, boxes = self._drag_slot(out, src, dst, boxes)
                        if problem:
                            boxes, popped = self._popup(boxes, tries=1)
                            if popped:
                                problem = f"画面上弹出了「{popup_name(popped)}」,先处理这个界面"
                            out.results.append(f"{text}:没成功({problem}),后面的操作先不做")
                            out.observe = failed = True
                            break
                        # 上场人数只在挪到空格时变:备战席 → 场上 +1,场上 → 备战席 -1;换位、场上挪场上、
                        # 备战席挪备战席都不变(原来的条件把下场写反了:2026-11-18 那局火花下场后还算 3/3,挡住了补人)
                        down = a.zone != "bench" and a.to_zone == "bench"
                        if occupied is not None and self.deployed and dst not in occupied and (up or down):
                            self.deployed = shift(self.deployed, 1 if up else -1)
                        moving = there = None
                        if occupied is not None:
                            moving, there = occupied.pop(src), occupied.pop(dst, None)
                            occupied[dst] = moving
                            if there:
                                occupied[src] = there
                            mc, tc = slot_copies.pop(src, 1), slot_copies.pop(dst, None)
                            slot_copies[dst] = mc
                            if tc is not None:
                                slot_copies[src] = tc
                        note = self._wrong_zone_note((moving, a.to_zone), (there, a.zone))
                        out.results.append(text + (f"(注意:{note})" if note else ""))
                        watch = watch or up or down
                        late = self._popup_new(occupied) or late
                    else:
                        p = layout[src]
                        shop = self.shop_now(boxes)
                        self._click(out, p.x, p.y)
                        boxes, _ = self._until(lambda b: find(b, "^出售") is not None, tries=SELL_TRIES)
                        sell = find(boxes, "^出售")
                        if sell is None:
                            out.results.append(f"{text}:点开角色后没找到「出售」按钮")
                            out.observe = True
                            break
                        self._click(out, sell.x, sell.y)

                        def sold(b, src=src, shop=shop) -> bool:
                            # 回执:弹出确认,或者出售按钮没了、这一格空了
                            if find(b, "^确认$") is not None:
                                return True
                            if find(b, "^出售") is not None:
                                return False
                            filled = occupied_slots(self.frame.image, shop, self.counts)
                            return filled is None or src not in filled

                        boxes, _ = self._until(sold, tries=SELL_TRIES)
                        confirm = find(boxes, "^确认$")
                        if confirm is not None:
                            self._click(out, confirm.x, confirm.y)
                            boxes, _ = self._until(lambda b: find(b, "^确认$") is None, tries=SELL_TRIES)
                        if occupied is not None:
                            gone = occupied.pop(src, None)
                            sold_n = slot_copies.pop(src, 1)
                            if gone:
                                out.sold.append(gone)
                                k = _dots(gone)
                                if copies[k]:
                                    copies[k] = max(0, copies[k] - sold_n)
                        if a.zone != "bench" and self.deployed:
                            self.deployed = shift(self.deployed, -1)
                        out.results.append(text)
                        watch = watch or a.zone != "bench"
                        late = self._popup_new(occupied) or late
                elif a.type == "refresh":
                    # 先确认商店开着:2026-11-18 那局梦境交织的弹窗把商店收了,程序还当开着,点的不是刷新
                    boxes = self.set_shop(out, boxes if boxes is not None else self._glance(), True)
                    if not self.shop:
                        out.results.append(f"{text}:商店没有打开")
                        out.observe = True
                        break
                    short = self._below_keep(a.keep_gold, self._refresh_cost(boxes)[0], "刷新价")
                    out.results.append(f"{text}:没刷新,{short}" if short else self._refresh(out, boxes, text))
                    out.observe = True
                    break
                elif a.type == "roll":
                    result, boxes = self._roll(out, a, boxes if boxes is not None else self._glance(), board,
                                               copies=copies, wait_until=star_up_until)
                    star_up_until = 0.0
                    out.results.append(result)
                    out.observe = True      # 买进来的牌和新商店交给模型看,这一轮后面的操作不做
                    break
                elif a.type == "open_crystals":
                    out.results.append(self.open_crystals() if self.open_crystals else "现在开不了晶矿")
                    out.observe = True
                    break
                elif a.type == "buy_exp":
                    result, ok = self._buy_exp(a, text)
                    out.results.append(result)
                    failed = failed or not ok
                    boxes = None      # 升级后界面变了(上场上限、商店价格),后面要用时重新看
                elif a.type in ("compose", "equip"):
                    done, boxes = self._equipment(a, text, out, occupied, boxes)
                    if done is None:
                        failed = True
                        break
                    if a.type == "compose" and any(x.type in ("compose", "equip") and not x.text for x in pending):
                        # 合成后装备栏会重新排序(2026-11-15 实机:和平手枪+折叠小刀合成后,原来 3 号的生命之花排到了 1 号),
                        # 之前给的编号不一定还对;按名字给的不受影响,接着做
                        out.results.append("合成后装备栏的顺序变了,后面按编号的合成 / 装备先不做:按上面的新装备栏重新给编号"
                                           "(text 写装备名的不受顺序影响)")
                        out.observe = True
                        break
                    _shift(pending, done)
                    watch = watch or (a.type == "equip" and "星徽" in out.results[-1])   # 星徽让角色加入羁绊
                elif a.type == "ready":
                    if others and (failed or (unchecked and not final)):
                        why = ("前面有操作没成功" if failed else
                               "这一批里有程序核对不了的操作(点击、拖拽等)")
                        out.results.append(READY_DEFERRED + f"{why}:先看操作之后的实际局面(上场人数、站位、装备),"
                                           "确认无误再发 ready")
                        out.observe = True
                        break
                    boxes = self.set_shop(out, boxes if boxes is not None else self._glance(), False)
                    note = self.before_ready() if self.before_ready else None
                    if note:
                        out.results.append(note)
                        out.observe = True
                        break
                    # 不管这一轮有没有别的操作,出战前都截一张:本局经历里「出战时前台几人」按它认(2026-11-20:
                    # ready 和上场一起发时,写进去的是回合开头的站位)
                    star_up_until = self._wait_buy(star_up_until)
                    stop = self.before_deploy() if self.before_deploy else None
                    if stop:
                        out.results.append(f"{text}:没有出战,{stop}")
                        out.observe = True
                        break
                    out.ready_image = self._grab().image
                    self._click(out, *READY_BUTTON)
                    shown, left = self._wait_ready()
                    if shown is not None and classify(shown) in POPUPS:
                        popped = classify(shown)
                        out.results.append(f"{text}:没有出战。" + POPUP_STOP.format(name=popup_name(popped)))
                        out.observe = True
                        break
                    blocked = self.answer_understaffed(out, shown)
                    if blocked:
                        out.results.append(f"{text}:{blocked}")
                        out.observe = True
                        break
                    if not left and shown is not None and classify(shown) == "prepare":
                        out.results.append(f"{text}:" + (NOT_STARTED_FULL if find(shown, BENCH_FULL) else NOT_STARTED))
                        out.observe = True
                        break
                    out.results.append(text)
                    out.ready = True
                    break
                else:
                    if boxes is None:
                        boxes = self._glance()
                    if a.type == "click_text" and a.text in BEHIND_SHOP:
                        boxes = self.set_shop(out, boxes, False)   # 商店开着时点不到这些按钮
                    elif a.type == "drag":
                        boxes = self._close_shop(out, boxes)       # 拖道具/角色/阿哈装备前先关商店,露全道具栏和棋盘
                        panel = aha_view.aha_panel(self._grab().image, self.shop)
                        if decision_shop and not self.shop:
                            # 模型看的是商店展开态坐标,收起后把棋盘与面板坐标换算过去;阿哈面板收起后的位置随面板块数变,按画面找
                            a = _remap_drag(a, self.counts, panel)
                        if panel is not None and None not in (a.x2, a.y2) and _inside(panel, a.x2, a.y2):
                            self.aha_stale = True                  # 阿哈小道具(拆装扳手、冶金炉、特权赋予卡)改了阿哈的装备
                    out.results.append(self.raw(a, boxes))
                    if a.type != "wait":
                        boxes = self._look()
                        if privilege_panel(boxes):
                            popped = "privilege_choice"
                            out.observe = True
                            break
                        shown = classify(boxes)
                        if shown in POPUPS and any(x.type in CHECKED | {"ready", "roll", "refresh"} for x in pending):
                            # 模型自己点开的面板(开拓商店等)后面跟着点击是在面板上操作;跟着买卖、上场、出战就落在面板上了
                            popped = shown
                            out.results.append(POPUP_STOP.format(name=popup_name(shown)))
                            out.observe = True
                            break
                        if (a.type == "drag" and self.frame is not None and self.on_shop_closed is not None
                                and shop_state(boxes) is False and read_panel(boxes) is None):
                            self.on_shop_closed(self.frame.image, boxes)
            except ViewChanged as e:      # 这个操作做到一半时暂停过,画面被人动了:不接着做
                out.results.append(f"{text}:没做完;{e}")
                out.observe = out.held = True
                if progress is not None and running >= 0:
                    progress.end(running, out.results[mark:], failed=True)
                    running = -1
                break
            except UserInterrupt:
                raise
            except Exception as e:
                out.results.append(f"{text}:失败({type(e).__name__}: {e})")
                out.observe = True
                if progress is not None and running >= 0:
                    progress.end(running, out.results[mark:], failed=True)
                    running = -1
                break
            finally:
                out.timings.append([a.type, round(time.monotonic() - started, 2)])
                if self.phases is not None:
                    self.phases.end()
        if progress is not None:
            if running >= 0:
                progress.end(running, out.results[mark:])
            progress.skip_rest()        # 中途停下(弹窗、没成功、商店没开)时,后面的标成没执行
        if watch and late and popped is None and not out.ready:
            # 最后一步让奇兽花园、梦境交织、巡海游侠第一次凑到某档:弹窗要过一两秒才出来,这里不等的话,
            # 主循环紧接着截的图里还没有弹窗,模型拿到的是旧界面、只能 recheck(2026-12-18 那局 2-7 共舞、3-1 任命)。
            # 别的上场、下场照旧不等(移动只看像素确认,要快)
            _, popped = self._popup(tries=LATE_POPUP_TRIES)
            if popped:
                out.results.append(f"最后一步之后画面上弹出了「{popup_name(popped)}」:先处理这个界面,回到备战后按新局面再发")
                out.observe = True
        stopped = out.observe and last not in (None, "refresh", "roll", "open_crystals")   # 正常停下来看新商店的不算
        if popped is None and not out.ready and (failed or stopped):
            # 有操作没成功(弹窗挡住时,装备、合成、出售报的原因不对):看一眼画面上是不是盖着弹窗。
            # 最后一步上场后才弹出来的:奇兽花园的免费招聘在上面已经等过,别的弹窗下一步主循环截图时会认出来
            _, popped = self._popup(tries=1)
            if popped:
                name = popup_name(popped)
                out.results.append(f"画面上弹出了「{name}」,上面没成功的操作多半是被它挡住的:先处理这个界面,"
                                   "回到备战后按新局面再发" if failed else POPUP_STOP.format(name=name))
                out.observe = True
        if not out.ready:
            star_up_until = self._wait_buy(star_up_until)
        out.occupied = occupied
        return out

    # ---------------------------------------------------------------- 道具(武装箱等)

    def _open(self, out: PrepareResult, x: float, y: float):
        """点开道具,返回选择面板。点得太快有时弹不出来(M7A 记的游戏 bug),就按住一会儿再点一次。"""
        self._click(out, x, y)
        boxes, _ = self._until(lambda b: read_panel(b) is not None, tries=8)
        panel = read_panel(boxes)
        if panel is None:
            self.device.drag(x, y, x, y, duration=0.25)
            out.marks.append({"type": "click", "x": x, "y": y})
            boxes, _ = self._until(lambda b: read_panel(b) is not None, tries=12)
            panel = read_panel(boxes)
        if panel is not None and not panel[1]:
            # 标题先出来、选项还在动画里:再等几眼选项到齐
            boxes, _ = self._until(lambda b: bool((read_panel(b) or ("", []))[1]), tries=8)
            panel = read_panel(boxes) or panel
        return panel

    def peek(self, out: PrepareResult, x: float, y: float, index: int) -> tuple[str, list[str]] | None:
        """点开道具看选项,不选,点空白处收起(道具留着)。返回(道具名, 选项)。

        聘用书打开后必须选一个才能关闭,点空白关不掉(维护者 2026-12-21;那局 3-5 程序点开看完关不上,
        接着开商店一直提示「该状态下不可使用」,卡住)。这类面板,以及点了空白还开着的面板,不再去关,
        记进 out.forced、停下来交给模型当场选。"""
        panel = self._open(out, x, y)
        if panel is None:
            return None
        title, options = panel
        seen = (title, [o.text for o in options])
        if MUST_PICK not in title:
            self._click(out, *CLOSE_POINT)
            _, closed = self._until(lambda b: read_panel(b) is None, tries=6)
            if closed:
                out.seen[index] = seen
                return seen
        out.forced = (index, *seen)
        out.observe = True
        return seen

    def take(self, out: PrepareResult, x: float, y: float, name: str,
             panel: tuple[str, list[TextBox]] | None = None) -> str:
        """点开道具,选名字为 name 的选项。返回结果说明(成功时以「拿到」开头)。
        拿的是装备时等它飞进装备栏再返回:面板一关就紧接着合成,装备栏里还没有它,报「凑不齐材料」、
        合成前后件数也对不上(2026-12-18 那局 1-9、2-4)。
        panel:已经开着的选择面板(关不掉的聘用书等),直接在上面选,不点备战席。"""
        bag = None
        if self.equipment is not None and name in self._gear():
            try:
                bag = len(self.equipment.read(self._grab().image))
            except Exception:  # noqa: BLE001 - 读不了装备栏就不等
                bag = None
        locked = panel is not None
        if panel is None:
            panel = self._open(out, x, y)
            if panel is None:
                return "没有打开选择面板"
        title, options = panel
        pick = next((o for o in options if o.text == name), None) or next((o for o in options if name and name in o.text),
                                                                          None)
        if pick is None:
            if locked or MUST_PICK in title:
                return f"{title}里没有「{name}」,可选 {'、'.join(o.text for o in options)}(面板还开着,必须选一个才能关闭)"
            self._click(out, *CLOSE_POINT)
            self.sleep(0.6)
            return f"{title}里没有「{name}」,可选 {'、'.join(o.text for o in options)}(没选,道具留着)"
        self._click(out, pick.x, pick.y - 0.08)   # 选项卡片(名字上方的图标处)
        self.sleep(0.5)                            # 选中有动画,确认按钮要等选中生效才点得动
        boxes = self._glance()
        if read_panel(boxes) is not None:          # 还要确认
            ok = find(boxes, "^(确认|确定|选择)$")
            if ok is not None:
                self._click(out, ok.x, ok.y)
                boxes, _ = self._until(lambda b: read_panel(b) is None, tries=10)
        if read_panel(boxes) is not None:
            return f"点了「{name}」但选择面板还在,没拿成"
        if bag is not None and pick.text in self._gear():
            self._until(lambda _: len(self.equipment.read(self.frame.image)) > bag, tries=EQUIP_TRIES, read=False)
        return f"拿到 {name}(来自{title})"

    # ---------------------------------------------------------------- 装备

    def _settled_bag(self) -> list[Item]:
        """装备栏读稳了再交出去:连续两眼读到一样的才算(装上、合成后装备栏会重新排一次)。
        原来固定等 1 秒、再等整屏静止后读一次。"""
        last = None
        items: list[Item] = []
        for _ in range(EQUIP_TRIES):
            items = self.equipment.read(self._grab().image)
            names = [(i.index, i.name) for i in items]
            if names == last:
                return items
            last = names
            self.sleep(POLL)
        return items

    def _confirm_compose(self, out: PrepareResult, ok, text: str, area=CONFIRM_AREA) -> bool:
        """点合成确认框的 ✓。确认框有弹出动画,动画中点击会落空(2026-11-14 实机);点了还在就再点,
        最后取消,不能把它留在屏幕上。点不下去返回 False(结果里记下原因)。"""
        for _ in range(3):
            self.sleep(0.4)
            ok = find_compose_confirm(self._grab().image, area) or ok
            self._click(out, *ok)
            _, gone = self._until(lambda _: find_compose_confirm(self.frame.image, area) is None, tries=8, read=False)
            if gone:
                return True
        self._click(out, *cancel_point(ok))
        self.sleep(0.8)
        out.results.append(f"{text}:合成确认点不下去,已取消")
        out.observe = True
        return False

    def _cancel_compose(self, out: PrepareResult, ok) -> bool:
        """点合成确认框的 ✗,返回框关掉了没有(弹出动画中点击会落空,点了还在就再点)。"""
        for _ in range(3):
            self.sleep(0.4)
            self._click(out, *cancel_point(find_compose_confirm(self._grab().image) or ok))
            _, gone = self._until(lambda _: find_compose_confirm(self.frame.image) is None, tries=8, read=False)
            if gone:
                return True
        return False

    def _wrong_recipe(self, image, ok, item: Item, target: Item) -> str:
        """确认框里的「A + B = C」明确不是要合成的两件时返回框里的内容,对得上或认不出时返回空。合成不可逆,点 ✓ 前核对。"""
        if not item.name or not target.name or item.guessed or target.guessed:
            return ""
        *parts, product = aha_view.read_confirm(image, ok, self.equipment)
        want = Counter((family(item.name), family(target.name)))
        if not Counter(p for p in parts if p) - want:
            return ""
        return f"{' + '.join(p or '认不出' for p in parts)} = {product or '认不出'}"

    def _equipment(self, a: Action, text: str, out: PrepareResult, occupied,
                   boxes: list[TextBox] | None) -> tuple[int | None, list[TextBox] | None]:
        """合成或装备。成功返回(装备栏里被用掉的编号, 最新界面文字);失败时记下原因、返回 (None, boxes) 停下来。"""
        if self.equipment is None:
            out.results.append(f"{text}:没有装备识别(知识库还没同步)")
            return None, boxes
        if a.type == "equip" and a.zone != "aha":
            src = (a.zone, a.index - 1)
            if occupied is not None and src not in occupied:
                out.results.append(f"{text}:{slot_text(a.zone, a.index)}没有角色")
                return None, boxes
        boxes = self._close_shop(out, boxes)
        before = self._bag(self.equipment.read(self._grab().image))
        if a.text:
            # 按名字找:拿武装箱、合成之后装备栏会整栏重排,名字不受影响(2026-12-07 那局 103 次决策里约 11 次
            # 花在编号对不上上)。刚拿进来的装备还在往装备栏飞,没找到就等装备栏读稳了再找一次
            picked, why = self._pick(a, before)
            if picked is None:
                before = self._bag(self._settled_bag())
                picked, why = self._pick(a, before)
            if picked is None:
                out.results.append(f"{text}:{why};装备栏现在是 {format_items(before, coords=True)}")
                out.observe = True
                return None, boxes
            item, target = picked
        else:
            if len(before) < max(a.item or 0, a.onto or 0):
                before = self._bag(self._settled_bag())   # 刚拿进来的装备还在飞(2026-12-07 那局读到「现在有 0 件」)
            now = [i.name for i in before]
            # 装备栏原来是空的、现在只有 1 件(拿了一个箱子):编号 1 只能是它
            only = self.bag_seen == [] and len(before) == 1 and a.item == 1 and a.type == "equip"
            if self.bag_seen is not None and not only and bag_moved(self.bag_seen, now):
                out.results.append(f"{text}:装备栏和你给编号时不一样了(前面的操作把装备拿进或放回了装备栏,整栏重排),"
                                   f"这件和后面按编号的合成 / 装备先不做(text 写装备名不受重排影响):"
                                   f"装备栏现在是 {format_items(before, coords=True)}")
                out.observe = True
                self.bag_seen = now
                return None, boxes
            item = next((i for i in before if i.index == a.item), None)
            if item is None:
                out.results.append(f"{text}:装备栏没有第 {a.item} 件(现在有 {len(before)} 件)")
                out.observe = True
                return None, boxes
            target = None
            if a.type == "compose":
                target = next((i for i in before if i.index == a.onto), None)
                if target is None or a.onto == a.item:
                    out.results.append(f"{text}:装备栏没有第 {a.onto} 件")
                    out.observe = True
                    return None, boxes
        if a.type == "compose" and (item.aha or target.aha):
            out.results.append(f"{text}:阿哈装备不能在装备栏里合成,只能交给阿哈(equip 的 zone 写 aha),"
                               f"拖到阿哈面板上和阿哈身上的装备合成;装备栏现在是 {format_items(before, coords=True)}")
            out.observe = True
            return None, boxes
        if a.type == "equip" and a.zone == "aha":
            return self._equip_aha(text, out, item, before, boxes)
        if a.type == "equip" and item.aha:
            out.results.append(f"{text}:{item.name or '这件'}是阿哈装备,只能交给阿哈(equip 的 zone 写 aha),不能给角色")
            out.observe = True
            return None, boxes
        if a.type == "compose":
            ok, wrong = None, ""
            # 牵涉左边的列时,没弹确认框或合到了别的装备上,反过来再拖一次(同 M7A)
            for reverse in ((False, True) if max(item.index, target.index) > ROWS else (False,)):
                grab, drop, x = compose_drag(item, target, reverse=reverse)
                self.device.drag(grab.x, grab.y, x, drop.y, duration=0.6)
                self._park()
                out.marks.append({"type": "drag", "x": grab.x, "y": grab.y, "x2": x, "y2": drop.y})
                self._until(lambda _: find_compose_confirm(self.frame.image) is not None, tries=EQUIP_TRIES, read=False)
                shot = self.frame.image
                ok = find_compose_confirm(shot)
                wrong = self._wrong_recipe(shot, ok, item, target) if ok is not None else ""
                if ok is not None and not wrong:
                    break
                if wrong and not self._cancel_compose(out, ok):
                    out.results.append(f"{text}:确认框里是 {wrong},不是要合成的两件,没有确认;取消没点下去,确认框还开着")
                    out.observe = True
                    return None, boxes
            if wrong:
                out.results.append(f"{text}({item.name}+{target.name}):拖过去后确认框里是 {wrong},不是要合成的两件,"
                                   f"已取消,没有合成;装备栏现在是 {format_items(self._bag(self._settled_bag()), coords=True)}")
                out.observe = True
                return None, boxes
            if ok is None:
                # 留一张现场图:是拖拽没触发、还是确认框换了样式,只能靠它判断(2026-11-16 两次合成都没确认框)
                try:
                    debug = paths.data_dir() / "debug"
                    debug.mkdir(parents=True, exist_ok=True)
                    shot.save(debug / f"compose-{time.strftime('%H%M%S')}.png")
                except Exception:  # noqa: BLE001 - 存图失败不影响结果
                    pass
                out.results.append(f"{text}({item.name or '?'}+{target.name or '?'}):没有出现合成确认,"
                                   "这两件可能不能合成(截图已存 data/debug,可用 cwagent 排查)")
                out.observe = True
                return None, boxes
            if not self._confirm_compose(out, ok, text):
                return None, boxes
            after = self._settled_bag()
            if len(after) != len(before) - 1:
                out.results.append(f"{text}:点了确认,但装备栏从 {len(before)} 件变成 {len(after)} 件(合成应该少 1 件),"
                                   f"可能没合成成功,以截图为准;装备栏现在是 {format_items(after, coords=True)}")
                out.observe = True
                return None, boxes
            used = (item.index, target.index)
            keep = [i.name for i in before if i.guessed and i.index not in used]   # 之前推断过名字、这次没用掉的
            rest = Counter(i.name for i in before if i.name and not i.guessed and i.index not in used)
            fresh = [i for i in after if i.name and (Counter(x.name for x in after if x.name) - rest)[i.name] > 0]
            if len(fresh) == 1:
                self.unknown_names = keep
                product = f"{fresh[0].name}(现在是 {fresh[0].index} 号)"
            else:
                # 成品图标认不出时按配方推断(2026-12-07 那局两次合成小小巨人星徽都报「认不出」,装上后也没算进羁绊)
                guess = family(a.text) if a.text else self._recipe(item.name, target.name)
                unknown = [i for i in after if i.name is None and not i.hacked]
                self.unknown_names = [guess] if guess and not keep and len(unknown) == 1 else []
                spot = next((i.index for i in unknown), None) if self.unknown_names else None
                product = (f"{guess}(现在是 {spot} 号,图标没认出,按配方推断)" if spot else
                           f"{guess}(图标没认出,按配方推断)" if guess else "认不出的装备")
            self._bag(after)
            out.results.append(f"{text}({item.name or '认不出'}+{target.name or '认不出'}):合成了 {product};"
                               f"装备栏现在是 {format_items(after)}")
            self.bag_seen = [i.name for i in after]
            return max(item.index, target.index), boxes
        # 装备给角色
        src = (a.zone, a.index - 1)
        layout = {(s.zone, s.index): s for s in slots(self.shop_now(boxes), self.counts)}
        if src not in layout:
            out.results.append(f"{text}:没有{slot_text(a.zone, a.index)}这个格子")
            return None, boxes
        dst = layout[src]
        self.device.drag(item.x, item.y, dst.x, dst.y, duration=0.6)
        self._park()
        out.marks.append({"type": "drag", "x": item.x, "y": item.y, "x2": dst.x, "y2": dst.y})
        # 回执:装备栏少了一件,或者弹出合成确认。
        # 角色身上已有一件简易装备时,再装一件简易装备会合成,也弹「A + B = 成品」要点 ✓(维护者 2026-11-18)
        self._until(lambda _: find_compose_confirm(self.frame.image) is not None
                    or len(self.equipment.read(self.frame.image)) != len(before), tries=EQUIP_TRIES, read=False)
        merged = find_compose_confirm(self.frame.image)
        if merged is not None and not self._confirm_compose(out, merged, text):
            return None, boxes
        after = self._settled_bag()
        name = item.name or "认不出的装备"
        if len(after) != len(before) - 1:
            out.results.append(f"{text}({name}):装备栏没有变化,可能没装上(角色的装备可能已经满了)")
            out.observe = True
            return None, boxes
        if not item.guessed and _lost(before, after) not in (None, Counter({item.name: 1})):
            lost = "、".join(n for n in _lost(before, after).elements()) or "?"
            out.results.append(f"{text}:装备栏少掉的不是 {name}(少了 {lost}),可能装错了;"
                               f"装备栏现在是 {format_items(after)}")
            out.observe = True
            return None, boxes
        self.unknown_names = [i.name for i in before if i.guessed and i is not item]
        self._bag(after)
        who = occupied.get(src, "") if occupied is not None else ""
        # 特权版和普通版同一个图标,名字上不带「·特权」:回执和本局档案要带上,不然穿上以后就只记成普通版
        # (2026-12-18 那局碎星斩舰刀·特权、高周波电锯·特权都这样)
        worn = item.name + PRIVILEGE if item.name and item.privileged and not item.name.endswith(PRIVILEGE) else item.name
        out.results.append(f"{text}:{worn or name} 给了 {who or slot_text(a.zone, a.index)}"
                           + (",和身上的简易装备合成了(点了确认)" if merged is not None else ""))
        if who and worn:
            out.equipped.append((who, worn))
        if self.bag_seen is not None:
            self.bag_seen = [i.name for i in after]    # 后面的编号由 _shift 跟着顺移,和这一栏对得上
        return item.index, boxes

    def _equip_aha(self, text: str, out: PrepareResult, item: Item, before: list[Item],
                   boxes: list[TextBox] | None) -> tuple[int | None, list[TextBox] | None]:
        """把阿哈装备拖到阿哈面板上:和阿哈标着「可合成」的那一格合成,弹出贴在面板旁的确认框,读出「A + B = C」再点 ✓。
        商店已经收起(面板在面板合集里的位置随羁绊变,按颜色找)。合成后按确认框更新阿哈的装备格,拿不准时重新点开详情读。"""
        panel = aha_view.aha_panel(self._grab().image, False)
        if panel is None:
            out.results.append(f"{text}:没找到左上的阿哈面板(欢愉羁绊没激活时没有阿哈)")
            out.observe = True
            return None, boxes
        name = item.name or "认不出的装备"
        self.device.drag(item.x, item.y, panel[0], panel[1], duration=0.6)
        self._park()
        out.marks.append({"type": "drag", "x": item.x, "y": item.y, "x2": panel[0], "y2": panel[1]})
        area = aha_view.CONFIRM_AREA
        self._until(lambda _: find_compose_confirm(self.frame.image, area) is not None
                    or len(self.equipment.read(self.frame.image)) != len(before), tries=EQUIP_TRIES, read=False)
        ok = find_compose_confirm(self.frame.image, area)
        parts: list[str | None] = []
        if ok is not None:
            parts = aha_view.read_confirm(self.frame.image, ok, self.equipment)
            if not self._confirm_compose(out, ok, text, area):
                return None, boxes
        after = self._settled_bag()
        if len(after) != len(before) - 1:
            out.results.append(f"{text}({name}):装备栏没有变化,阿哈没有收下。只有阿哈装备(右下角粉色面具)能交给阿哈;"
                               "也可能是阿哈开着的格子里已经没有能合成的简易装备")
            out.observe = True
            return None, boxes
        self._bag(after)
        _, b_name, c_name = (parts + [None, None, None])[:3]
        if ok is not None:
            done = f"和阿哈身上的 {b_name or '认不出的装备'} 合成了 {c_name or '认不出的装备'}"
        else:
            done = "放进了阿哈的空格(没有弹出合成确认)"
        # 阿哈的装备整局固定,合成结果确认框里写着:按它更新,不用再点开详情卡;拿不准(没读过卡、成品认不出、没弹确认)才重读
        if not (ok is not None and c_name and self.aha is not None and self.aha.merged(c_name, self.book)):
            self.aha = self.read_aha(out)
        card = f";阿哈的装备:{aha_view.describe(self.aha, self.book)}" if self.aha else ""
        out.results.append(f"{text}:{name} 交给了阿哈,{done}{card};装备栏现在是 {format_items(after)}")
        if self.bag_seen is not None:
            self.bag_seen = [i.name for i in after]
        return item.index, boxes

    def read_aha(self, out: PrepareResult | None = None) -> "aha_view.AhaCard | None":
        """点开阿哈详情卡读装备格,再点空白处关掉。商店要收着(展开时点面板商店会自己收起,面板也换了位置)。
        没有面板、卡没打开返回 None。"""
        if self.equipment is None:
            return None
        out = out or PrepareResult()
        panel = aha_view.aha_panel(self._grab().image, False)
        if panel is None:
            return None
        self._click(out, panel[0], panel[1])
        boxes, _ = self._until(aha_view.card_open, tries=10)
        card = aha_view.read_card(self.frame.image, boxes, self.equipment) if aha_view.card_open(boxes) else None
        self._click(out, *CLOSE_POINT)
        self._until(lambda b: not aha_view.card_open(b), tries=8)
        return card

    def name_unknown(self, items: list[Item]) -> list[Item]:
        """装备栏里认不出的格子,按合成时推断的名字依次对上(件数对不上就不填)。Runner 每轮读装备栏后也调用。"""
        return self._bag(items)

    def _bag(self, items: list[Item]) -> list[Item]:
        unknown = [i for i in items if i.name is None and not i.hacked]
        if self.unknown_names and len(unknown) == len(self.unknown_names):
            for i, n in zip(unknown, self.unknown_names):
                i.name, i.guessed = n, True
        return items

    def _recipe(self, a: str | None, b: str | None) -> str | None:
        if self.book is None or not a or not b:
            return None
        return self.book.recipes.get(tuple(sorted((family(a), family(b)))))

    def _pick(self, a: Action, items: list[Item]) -> tuple[tuple[Item, Item | None] | None, str]:
        """按 text 里的名字在装备栏里找:equip 找这件装备(写「·特权」的优先特权版,没写的优先普通版);
        compose 按成品名查配方,找出装备栏里的两件材料(也可以直接写「A+B」)。"""
        raw = (a.text or "").strip()
        want = _dots(family(raw.removesuffix("(效果翻倍)")))

        def named(n: str, skip: Item | None = None) -> list[Item]:
            return [i for i in items if i.name and _dots(family(i.name)) == _dots(family(n)) and i is not skip]

        if a.type == "equip":
            # 同名的阿哈版和普通版可能同时在栏里(2026-12-11 实机:普通光能电池和阿哈光能电池):给阿哈挑阿哈版,给角色挑普通版
            to_aha = a.zone == "aha"
            found = sorted(named(want), key=lambda i: (i.aha != to_aha, i.privileged != raw.endswith(PRIVILEGE)))
            return ((found[0], None), "") if found else (None, f"装备栏里没有「{raw}」")
        plain = [i for i in items if not i.aha]          # 阿哈装备不能在装备栏里合成
        if len(plain) != len(items):
            items = plain
        parts = [p for p in re.split(r"\s*[+＋]\s*", raw) if p]
        if len(parts) == 2:
            pairs = [(parts[0], parts[1])]
        elif self.book is not None:
            pairs = self.book.recipe(family(raw))
            if not pairs:
                return None, f"不知道「{raw}」的配方(text 写要合成的成品名,如「星航履」)"
        else:
            return None, "没有配方数据,改用 item、onto 写编号"
        for x, y in pairs:
            for i in named(x):
                j = named(y, skip=i)
                if j:
                    return (i, j[0]), ""
        need = " 或 ".join(f"{x}+{y}" for x, y in pairs)
        return None, f"装备栏里凑不齐「{raw}」的材料({need})"


def _remap_point(x: float, y: float, counts: dict[str, int] | None,
                 aha: tuple[float, float, float, float] | None = None) -> tuple[float, float]:
    """把商店展开时的棋盘(前/后台)或左上面板(阿哈面板、奇兽花园)坐标换算到商店收起后的位置。
    aha 是收起后在画面上找到的阿哈面板(中心和宽高);没给时按只有一块面板的位置算。"""
    opened = {(s.zone, s.index): s for s in slots(True, counts) if s.zone in ("front", "back")}
    closed = {(s.zone, s.index): s for s in slots(False, counts) if s.zone in ("front", "back")}
    hit = min(
        ((abs(x - s.x) + abs(y - s.y), key) for key, s in opened.items()
         if abs(x - s.x) < 0.029 and abs(y - s.y) < 0.048),
        default=None,
    )
    if hit is not None:
        dst = closed[hit[1]]
        return dst.x, dst.y
    ox0, oy0, ox1, oy1 = AHA_PANEL[True]
    if ox0 - 0.015 <= x <= ox1 + 0.015 and oy0 - 0.015 <= y <= oy1 + 0.015:
        cx0, cy0, cx1, cy1 = AHA_PANEL[False]
        if aha is not None:
            px, py, pw, ph = aha
            cx0, cy0, cx1, cy1 = px - pw / 2, py - ph / 2, px + pw / 2, py + ph / 2
        rx = max(0.0, min(1.0, (x - ox0) / (ox1 - ox0)))
        ry = max(0.0, min(1.0, (y - oy0) / (oy1 - oy0)))
        return cx0 + rx * (cx1 - cx0), cy0 + ry * (cy1 - cy0)
    return x, y


def _inside(box: tuple[float, float, float, float], x: float, y: float) -> bool:
    """(x, y) 落在以(中心 x, 中心 y, 宽, 高)给出的框里(四边各放宽 0.01)。"""
    cx, cy, w, h = box
    return abs(x - cx) <= w / 2 + 0.01 and abs(y - cy) <= h / 2 + 0.01


def _remap_drag(a: Action, counts: dict[str, int] | None,
                aha: tuple[float, float, float, float] | None = None) -> Action:
    if None in (a.x, a.y, a.x2, a.y2):
        return a
    x, y = _remap_point(a.x, a.y, counts, aha)
    x2, y2 = _remap_point(a.x2, a.y2, counts, aha)
    if (x, y, x2, y2) == (a.x, a.y, a.x2, a.y2):
        return a
    return a.model_copy(update={"x": x, "y": y, "x2": x2, "y2": y2})


def popup_name(screen: str) -> str:
    return SCREEN_NAMES.get(screen) or POPUP_NAMES.get(screen) or screen


def bag_moved(seen: list[str | None], now: list[str | None]) -> bool:
    """装备栏和模型给编号时看到的对不上:件数变了,或者同一个编号上两边都认得出、名字却不一样。认不出的格子不算。"""
    return len(seen) != len(now) or any(a and b and a != b for a, b in zip(seen, now))


def _lost(before: list[Item], after: list[Item]) -> Counter | None:
    """装备栏少了哪些装备(按名字);有认不出的格子时没法比,返回 None。"""
    if any(i.name is None for i in before + after):
        return None
    return Counter(i.name for i in before) - Counter(i.name for i in after)


def _shift(pending: list[Action], removed: int) -> None:
    """装备栏第 removed 件用掉后,后面的往前顺移:把还没执行的动作里引用的编号跟着改。

    还指着 removed 这个编号的,按「眼前装备栏的第几件」算,不改:那件已经用掉,只可能是照着用掉之后的装备栏写的
    (2026-12-07 那局给同一个角色连装两件,两次都写 1 号,原来第二次报「已经在前面的操作里用掉了」,白白多一轮)。"""
    for a in pending:
        for f in ("item", "onto"):
            v = getattr(a, f)
            if v and v > removed:
                setattr(a, f, v - 1)


def _dots(name: str) -> str:
    return re.sub(r"[·•・]", "·", name)


def roll_targets(wanted: list, costs: dict) -> tuple[dict, list[str]]:
    """roll 的目标名对上知识库里的角色名(2026-11-20 那局模型写成「刻律德拉」,正确是「刻律德菈」,程序照着找,
    一直找不到,还回报「现有 0 张」)。差一两个字的按最像的找并说明;对不上任何角色的不找。知识库读不到时照原样。"""
    if not costs:
        return {t.name: t for t in wanted}, []
    known = {_dots(n): n for n in costs}
    known.setdefault("开拓者", "开拓者")
    targets, notes = {}, []
    for t in wanted:
        name = known.get(_dots(t.name))
        if name is None:
            close = difflib.get_close_matches(_dots(t.name), list(known), n=1, cutoff=0.6)
            if not close:
                notes.append(f"没有叫「{t.name}」的角色,不找")
                continue
            name = known[close[0]]
            notes.append(f"没有叫「{t.name}」的角色,按「{name}」找")
        targets[name] = t.model_copy(update={"name": name})
    return targets, notes

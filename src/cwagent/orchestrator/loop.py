"""主循环:截图(等画面稳定)→ 识别界面 → 规则或模型决定 → 执行 → 记录。设计见 docs/TECH_DESIGN.md 4.2、第 7 节。

- 过场、加载、固定界面由规则处理,不调用模型;
- 需要判断的界面按「回合」组织(一个备战阶段或一个选择界面):回合内多轮对话,模型看得到自己之前的判断和
  执行结果;回合结束后对话丢弃,在本局经历里留一行(程序记录 + 模型写的回合小结),之后每个回合都能看到
  整局的经历(brain/ledger.py)。
"""

from __future__ import annotations

import itertools
import hashlib
import json
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from PIL import Image

from ..jsonfile import read_dict, write_atomic
from .phase_timing import PhaseTiming, measured
from ..brain.ledger import MAX_LINE, RunLedger, compact_node, next_node, node_briefs, node_types
from ..knowledge.affixes import AffixBook
from ..knowledge.equipment import EquipmentBook
from ..knowledge.guides import Guide, GuideAdvisor, brief, card
from ..brain.screen_agent import LOOKUP_NAMES, Action, Decision, Episode, ScreenAgent, action_text, slot_text, to_jsonable
from .. import paths
from ..device import UserInterrupt, ViewChanged
from ..llm import LLMStopped
from ..vision.battle import has_marker, read_action_value
from ..vision.board import (Portraits, Slot, back_hint, camera_matches, confirm_stars, detail_name, format_board,
                             recheck_diff)
from ..vision.board import slots as board_slots
from ..vision.buttons import lit
from ..vision.hud import read_crop, read_gold, read_hud
from ..vision.motion import frame_diff
from ..vision.ocr import Aliased, Ocr, TextBox, Timed, find, has
from ..vision.items import SHOP_VISIBLE_SLOTS, merge_items, read_items
from ..vision.items import catalog as item_catalog
from ..vision.items import describe as describe_items
from ..vision.cards import FIXED_UNITS
from ..vision.supply import describe as describe_supply
from ..vision.supply import read_supply
from ..vision.supply import required as supply_required
from ..vision.shop import (aha_card, check_prices, format_shop, free_refreshes, read_prices, read_shop, reread_names,
                           shop_state, trial_slots, two_star)
from ..vision import aha as aha_view
from ..vision.annotate import annotate, bond_icon, legend, save_image
from ..llm.base import ImageInput
from . import difficulty as difficulty_select
from . import run_summary, safety
from .entry import EntryNavigator
from .battle_watch import BattleWatcher
from .macros import (
    HpChange,
    companion_of_bubble,
    damage_text,
    find_orbs,
    open_crystals,
    read_companions,
    read_damage,
    read_hp_detail,
    survey_plane,
)
from ..vision.boxes import CLOSE_POINT, item_slots, read_panel
from ..vision.equipment import (
    HACK_MOD,
    ROW_Y,
    SCRIPT_PANEL_TITLE,
    cancel_point,
    family,
    find_compose_confirm,
    grid_top,
    in_equipment_bar,
    privilege_confirm,
    privilege_options,
    privilege_panel,
)
from ..vision import garden as chimeras
from . import situation
from .current import Current, Progress
from .pending import PendingDecision
from .prepare import (
    BENCH_FULL,
    REST,
    READY_DEFERRED,
    UNDERSTAFFED_CANCEL,
    UNDERSTAFFED_CONFIRM,
    PrepareExecutor,
    PrepareResult,
    understaffed_note,
)
from .screens import (
    CLOSE_CORNER,
    DIFFICULTY_HINT,
    GREY_CONFIRM,
    ROLES,
    OVERLAY_HINTS,
    SCREEN_NAMES,
    SPOTLIGHT_LAYOUT,
    TEA_BREAK_HINT,
    BATTLE_END_HINT,
    classify,
    final_text,
    node_outcome,
    settlement_info,
    companion_banner,
    companion_name,
    ENV_REFRESHES,
    invest_titles,
    investment_cards,
    investment_hint,
    result_page,
    paired_investment,
    PAIRED_INVEST_X,
    PAIRED_INVEST_TITLE_Y,
    trait_shop,
    intro_bosses,
    intro_text,
    meaningful,
    node_of,
    role_of,
    same_view,
    similar,
    text_signature,
)

ACTION_GAP = 0.7      # 每个操作之后等画面响应
STABLE_GAP = 0.3      # 判断画面是否稳定:隔这么久再截一张比较
STABLE_TRIES = 6      # 最多比几次(约 2 秒),还在动就用最后一帧
STABLE_DIFF = 3.0     # 缩略灰度图整屏逐像素平均差(0~255)低于这个值算稳定
# 备战界面上用点击类操作点「出战」时不执行(设计文档 7.1):出战只走 ready,出战前的晶矿、上场人数、停止预约检查才不会被绕过
DEPLOY_BY_READY = "没有点击:出战用 ready(程序出战前会核对晶矿、上场人数和停止预约)"
RECHECK_WAIT = 1.0    # 模型要求复查时先等这么久(动画放完)再重新截图识别
OTHER_TURNS = 8       # 备战以外的回合最多问几轮,超过就重新开一个回合(清掉对话;投资策略/光环多次刷新与开拓商店常到 4~5 轮)
STUCK_WARN = 3        # 同一节点第几次开备战回合时提醒模型前面没推进
HELD_CHANGED = "对局暂停过,继续后画面和暂停前不一样,剩下的操作没有执行:先看现在的局面"
STUCK_PAUSE = 5       # 同一节点开到第几次备战回合就暂停,请人处理
BOUNCE_PAUSE = 6      # 预处理期间界面连续切换这么多次仍未能进入模型决策就暂停,避免绕过 STUCK_PAUSE
DIFFICULTY_LLM_STEPS = 8   # 难度交给模型后最多调几步
ENV_GUIDES = 2             # 投资环境界面每个环境列几篇攻略
CONFIRM_TEXTS = ("确认", "确认选择", "确认更换")   # 选项界面的确认按钮:没选够时是灰的
LIT_TRIES = 8              # 点确认前等它亮起来最多看几眼(一眼约 0.2 秒)
CAMERA_WAIT = 3.0          # 进备战后最多等几秒镜头和商店开合对上
READY_SECONDS = 8          # 关键操作前等界面静下来最多等几秒
# 备战回合开头(1-1 除外)棋盘中间先播约 1.5 秒「备战阶段」横幅,横幅消失约 0.5 秒后商店自动展开(2026-12-21 录像)
SHOP_AFTER_BANNER = 1.5    # 横幅消失后再等几秒(等商店自动展开)才算就绪
SHOP_AUTO_WAIT = 5.0       # 这个节点还没见过横幅和商店展开时至少等几秒(横幅一般在进备战界面后 2~4 秒才播)
ENV_EFFECT = 3.0           # 刚进投资环境选择时的特效时长(秒)
INVEST_WAITS = 8           # 投资界面最多等几次(每次 0.5 秒)三张卡都翻出来
DETAIL_PER_NODE = 3        # 每个节点最多点开几张认不出的卡看详情
RAIL_STEPS = 6             # 开拓商店界面停留这么多步还没关,程序直接关掉
# 一两秒后自己消失的过场(维护者 2026-11-16:「阿哈帮大忙了」相当于过场动画),认出就等,不叫模型
TRANSIENT = "阿哈帮大忙了|啊哈帮大忙了"
# 出战后到战斗画面之间的黑屏、羁绊特效(仙舟舰队的星槎)、「战斗开始」动画:这段时间里看不出界面、又没有能点的按钮,
# 就等着,不问模型(2026-11-18 那局出战后 5 次调用模型只得到「等待」)
POST_READY = 40.0
LEAVE_WAITS = 3          # 整局结算页的「下一步」还没显示、点了以后下一页还没出来时,各最多等几次(每次 1 秒;点过以后还在原页的只再等 1 次)
LEAVE_TRIES = 3          # 整局结算页的「下一步」最多点几次
END_WAITS = 3            # 战斗结算页读不出「点击空白加速」时最多等几次(每次 1 秒)再按原位置点
CLICKABLE = r"确认|取消|继续|跳过|选择|返回|关闭|下一步|开始对局|前往|领取"
UNKNOWN_DIFFICULTY = "未知"
# 放弃已有对局(M7A currency_wars_ui:MODE_END_BUTTON、END_MATCH_CONFIRM_BUTTON,1920x1080 换算成 x, y, 宽, 高)
ABANDON = r"^(结束|放弃)并结算$"
ABANDON_BUTTON = (0.66, 0.85, 0.13, 0.08)        # 模式菜单左下的「结束并结算」(实测在 0.73, 0.89)
ABANDON_POINT = (0.727, 0.889)
ABANDON_CONFIRM = (0.387, 0.644, 0.246, 0.087)   # 确认框里的「放弃并结算」
ABANDON_CONFIRM_POINT = (0.51, 0.687)
SPOTLIGHT_BUTTON = "^选择主角$"   # 首领节点备战界面右下的按钮(实机:商店开着时点不到)
BOSS_PREP_BUTTON = r"^(选择主角|出战)$"
BOSS_PREP_BUTTON_AREA = (0.86, 0.60, 0.14, 0.15)
SPOTLIGHT_INFO_CLOSE = (0.970, 0.060)   # 「主角光环与奇遇详情」右上角的 X(实机关掉过;M7A 也点这里)
CHOICE_SCREENS = {"supply", "strategy_choice", "environment_choice", "encounter_choice", "spotlight_choice",
                  "spotlight_info", "ranger", "dance", "garden", "hack", "tea_break", "clara_mod", "mentor", "dragon_bond",
                  "equipment_reward", "privilege_choice"}
CRYSTAL_TRIES = 2          # 同一节点开晶矿连续几次没开成就放过这个节点
# 待选择的弹窗(奇兽花园等)点「收起」后,备战界面左上出现的「展开」(M7A 的 PREP_EXPAND:1920 宽下 460~670, 38~126)
COLLAPSED_POPUP = (0.23, 0.03, 0.13, 0.095)
CENTER = (0.25, 0.12, 0.5, 0.55)                       # 棋盘中间:弹窗、奇遇伙伴动画出现的地方
# 左上角的面板合集(开拓商店、奇兽花园、欢愉、幻月游戏·愿力等羁绊面板)伸进了 CENTER,里面的文字随羁绊变化:「打开商店」
# 「有装备可合成」「等级3 73/80」「获得【开拓力】3」……原来按白名单逐条排除,补了三次还有漏的,漏一条就每个备战回合
# 等满 8 秒、跳过开晶矿和收集节点(2026-11-15、12-04 实机)。现在落在面板合集范围里的文字一律不算弹窗。
# 商店收起时边框约 x 0.15–0.34、y 0.13–0.43,3 块、4 块面板都挤在这个框里,上下顺序不固定(2026-12-04 实机);
# 前台第一张卡从 x 0.357 起,后台那行从 y 0.55 起。ready_prepare 先收起商店再判断,商店展开时面板右移下移不用管。
# 真弹窗是居中的,最左边一两段文字落进来,中间也还有别的文字
PANELS = (0.345, 0.48)                                 # 面板合集范围的右下角,左上角就是画面左上角
# 棋盘上本来就有的文字,以及一直挂着、不挡操作的提示
BOARD_TEXT = re.compile(r"^(备战阶段|试用)$|^备战席已满")
# 前台、后台两行的区域标题:前排高立绘、共舞连线会挡住一部分,读成「前区域」「区域」「台区域」,「台」还会认成「合」
# (2026-12-04 实机、历史记录)。不逐一列举读法,按顺序取自标题的至少两个汉字都算(参考 M7A 的 _board_rows_visible)
ROW_TITLES = ("前台区域", "后台区域")
# 出现这些界面说明之前的回合已经结束
CLOSES = {"battle", "battle_end", "node_result", "settlement", "run_intro", "home", "mode_select", "mode_resume",
          "abandon_confirm", "previous_run"}
# 局内决策页和明确的局内流程。通用弹窗、整局结算和阵容总结也可能出现在开局导航或清理旧局时。
IN_RUN = set(ROLES) | {"run_intro", "battle", "battle_end", "node_result", "deploy_confirm", "empty_front", "quit_dialog"}


@dataclass
class RunOptions:
    max_steps: int = 600
    max_minutes: float = 120
    approve: Callable[[Decision], bool] | None = None   # 逐步确认(返回 False 则跳过本次操作)
    stop: threading.Event = field(default_factory=threading.Event)
    on_step: Callable[[dict], None] | None = None       # 每一步的记录,给网页实时推送


def battle_line(node: str, summary: str, result: str | None, before: int | None, after: int | None,
                detail: str = "", damage: str = "") -> str:
    """本局经历里战斗那一行:先写结算页上的胜负和战前、战后的小队生命,再写伤害占比、战斗中读到的进度、剩余行动值、阵亡、提示。

    detail 是结算页「小队生命值结算说明」的逐项明细(输了才读,如「基础伤害 -10、未完成进度伤害 -8、长线作战 +2」),
    写在小队生命变化后面的括号里;damage 是结算页「数据统计」面板算出的伤害占比。
    战斗中最后一次读到的进度常被大招特效挡住(赢了只读到 87%),赢了就按 100% 写,免得和胜负对不上;
    赢了的那场最后读到的剩余行动值就是赢时的余量(维护者 2026-12-06:让模型知道通关了还剩多少)。"""
    head = [result or "胜负没读到"]
    if before is not None and after is not None:
        head.append(f"小队生命 {before} → {after}({after - before:+d}" + (f":{detail}" if detail else "") + ")")
    elif after is not None:
        head.append(f"战后小队生命 {after}" + (f"({detail})" if detail else ""))
    elif detail:
        head.append(f"小队生命变化:{detail}")
    if result == "胜":
        summary = re.sub(r"进度 (\d+)% → 最后读到 \d+%", r"进度 \1% → 100%", summary)
        summary = summary.replace(",最后读到 ", ",赢时约剩 ", 1) if "剩余行动值 开打" in summary else summary
    return f"[{node} 战斗] {','.join(head)};" + (f"伤害占比 {damage};" if damage else "") + summary


ITEM_BAR = (0.74, 0.10, 0.19)   # 右上角道具栏:x 下限(覆盖最多 6 格,第 6 格中心 0.761)、y 范围(拖动前已收起商店)
# y 上限原来是 0.22,盖住了装备栏第 1 格(格子上沿 y≈0.197):从第 1 件装备拖动被当成拖道具(2026-11-18 那局)


GEAR_ITEMS = {350101, 350102, 350103}   # 拆装扳手、精密拆装扳手、冶金炉:用了会取下或重掷角色身上的装备
PRIVILEGE_CARD = 350104
ZONE_NAMES = {"front": "前台", "back": "后台", "bench": "备战席"}
SURVEY_WAITS = 3   # 新位面第一个备战回合界面静不下来时,最多再等几轮才交给模型
SHOP_WAITS = 3     # 开场动画期间商店打不开时,每个节点最多再等几轮才交给模型
PREP_BANNER_REGION = (0.3, 0.35, 0.4, 0.25)   # 进入备战时屏幕中央「备战阶段」横幅
NOT_NOW = "该状态下不可使用"    # 开场动画期间点商店,游戏在上方提示这句、不打开商店
FREE_LOOKS = 3   # 每个回合最多几轮只看不操作(zoom、inspect、recheck)不占决策次数
GRACE_TURNS = 1  # 决策次数用完时,最后一轮被程序打断(合成后装备栏重排、操作没成功),再给几轮看结果


def _companion_book() -> list[dict]:
    try:
        from ..knowledge.companions import CompanionBook

        return CompanionBook().all()
    except Exception:  # noqa: BLE001 - 档案读不出就只靠句式认名字
        return []


def _tail(text: str, room: int) -> str:
    """超长时留后面 room 个字,前面用「…」代替。"""
    return text if len(text) <= room else "…" + text[-(room - 1):]


# 本局经历里不记的操作:只看不动的(放大、复查、查看)、纯坐标点击、刷新按钮、确认类按钮(设计文档 6.2「去掉坐标等程序细节」,
# 输入降噪研究第 5 条;完整流水在 steps.jsonl)
NOISE_OPS = re.compile(r"^(点击 \(|放大区域|复查|查看|等待|按键 |点击「刷新|点击「(确认|确定|选择|确认选择|确认更换|下一步|返回[^」]*)」$)")
OP_COORD = re.compile(r"\s*\(\d?\.\d+,\s*\d?\.\d+\)")
OP_NOTE = re.compile(r";?\s*程序记的[^;|]*?以截图为准(?:\(结果看新截图\))?")


def brief_ops(done: list[str]) -> str:
    """回合里做过的操作,给本局经历用:去掉上面那些、坐标和程序自己的提示,连续相同的合成「×N」。"""
    out: list[list] = []
    for d in done:
        if d.startswith(READY_DEFERRED) or NOISE_OPS.match(d):
            continue
        d = OP_NOTE.sub("", OP_COORD.sub("", d)).strip(";: ")
        if not d:
            continue
        if out and out[-1][0] == d:
            out[-1][1] += 1
        else:
            out.append([d, 1])
    return ";".join(d + (f"×{n}" if n > 1 else "") for d, n in out)


def _plain(o):
    """numpy 的数字(OCR 坐标等)转成普通数字再写 JSON。"""
    return o.item() if hasattr(o, "item") else str(o)


def _row_title(text: str) -> bool:
    """被挡住一部分的区域标题:去掉汉字以外的字符(「·前台区域」),按顺序取自「前台区域」或「后台区域」的至少两个字。"""
    chars = re.sub(r"[^\u4e00-\u9fff]", "", text).replace("合", "台")

    def within(title: str) -> bool:
        rest = iter(title)
        return all(c in rest for c in chars)

    return len(chars) >= 2 and any(within(t) for t in ROW_TITLES)


def overlay_texts(boxes: list[TextBox]) -> list[str]:
    """棋盘中间不该有的文字(弹窗、奇遇伙伴动画等):两个以上汉字,不在左上角面板合集里,也不是区域标题这类本来就有的字。"""
    x, y, w, h = CENTER
    return [b.text for b in boxes if x <= b.x <= x + w and y <= b.y <= y + h
            and not (b.x < PANELS[0] and b.y < PANELS[1])
            and re.search(r"[\u4e00-\u9fff]{2,}", b.text) and not BOARD_TEXT.match(b.text) and not _row_title(b.text)]


def prep_banner(boxes: list[TextBox]) -> bool:
    """备战回合开头棋盘中间的「备战阶段」横幅(实机读在 0.50, 0.47)。左上角常驻的「备战阶段」标签在 CENTER 上方,
    不算;横幅不当弹窗(BOARD_TEXT),由 ready_prepare 单独等它播完、商店自动展开。"""
    x, y, w, h = CENTER
    return any(x <= b.x <= x + w and y <= b.y <= y + h and re.search(r"备战阶|战阶段", b.text) for b in boxes)


def forced_panel_text(boxes: list[TextBox], forced: tuple[int, str, list[str]] | None) -> str:
    """备战界面上开着的道具选择面板(聘用书打开后必须选完才能关,程序点开看时关不掉):告诉模型要当场选、怎么选。
    没有面板返回空串。"""
    panel = read_panel(boxes)
    if panel is None:
        return ""
    title, options = panel
    names = "、".join(o.text for o in options) or "选项没读出来,看截图"
    index = forced[0] if forced is not None else 1
    return (f"道具的选择面板开着:「{title}」,可选 {names}。这个道具打开后必须选一个才能关闭,选完之前商店、上下场等操作都用不了;"
            f"先用 take 选(index 填 {index},text 填选项名)。")


def _is_item(s: Slot, boxes: list[TextBox]) -> bool:
    """备战席里带「开启」的是武装箱一类的道具(维护者告知),头像比对会把它认成某个角色。"""
    return s.zone == "bench" and any(b.text == "开启" and abs(b.x - s.x) < 0.035 and abs(b.y - s.y) < 0.065
                                     for b in boxes)


_REAL_SLEEP = time.sleep


class Trace:
    def __init__(self, root: Path):
        self.root = root
        (root / "shots").mkdir(parents=True, exist_ok=True)
        self._f = (root / "steps.jsonl").open("a", encoding="utf-8")
        self._image_paths: dict[str, str] = {}
        self.stamp: Callable[[dict], None] | None = None   # 写记录前补上耗时(Runner 设置)
        self.current = Current(root / "current.json")      # 此刻在做什么(游戏内悬浮窗读)

    def shot(self, step: int, image: Image.Image) -> str:
        name = f"shots/{step:04d}.jpg"
        img = image.convert("RGB")
        img.thumbnail((960, 540))
        img.save(self.root / name, quality=72)
        return name

    def _serialize_messages(self, messages) -> list[dict]:
        serialized = []
        for message in messages:
            item = message.model_dump(exclude={"images", "snapshot"})
            item["images"] = []
            for image in message.images:
                digest = hashlib.sha256(image.data.encode("ascii")).hexdigest()[:20]
                if digest not in self._image_paths:
                    self._image_paths[digest] = save_image(self.root, digest + ".jpg", image)
                item["images"].append({**image.model_dump(exclude={"data"}), "path": self._image_paths[digest]})
            serialized.append(item)
        return serialized

    def request(self, step: int, system: str, messages, *, tools: list[dict] | None = None,
                subrequests: list[dict] | None = None) -> str:
        """保存实际请求,图片按内容引用,回放保留消息角色、工具定义和本轮所有子请求(lookup、无效重问、网络重试)。"""
        payload: dict = {"system": system, "messages": self._serialize_messages(messages)}
        if tools is not None:
            payload["tools"] = tools
        if subrequests:
            subs = []
            for sub in subrequests:
                entry = {k: v for k, v in sub.items() if k not in ("messages", "system", "tools")}
                if sub.get("system") and sub["system"] != system:
                    entry["system"] = sub["system"]
                entry["messages"] = self._serialize_messages(sub.get("messages") or [])
                subs.append(entry)
            payload["subrequests"] = subs
        path = self.root / "requests" / f"{step:04d}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, default=_plain), encoding="utf-8")
        return path.relative_to(self.root).as_posix()

    def pending(self, step: int, **info) -> PendingDecision:
        """模型决策中的这一步(pending.json,网页实时显示),决策结束后 close。"""
        return PendingDecision(self.root / "pending.json", {"step": step, **info})

    def meta(self, **fields) -> None:
        """合并写入 meta.json(模型、难度、开始与结束时间、结果)。"""
        path = self.root / "meta.json"
        data = read_dict(path)
        data.update(fields)
        write_atomic(path, json.dumps(data, ensure_ascii=False, indent=1))

    def write(self, record: dict) -> None:
        if self.stamp is not None:
            self.stamp(record)
        self._f.write(json.dumps(record, ensure_ascii=False, default=_plain) + "\n")
        self._f.flush()

    def close(self) -> None:
        self._f.close()


class Runner:
    def __init__(self, device, brain: ScreenAgent, trace: Trace, *, ocr: Ocr | None = None,
                 on_companion: Callable[[str, str], None] | None = None, log: Callable[[str], None] = print,
                 difficulty: str = "A8-1", portraits: Portraits | None = None, prepare_turns: int = 8,
                 settle: bool = True, equipment: EquipmentBook | None = None, guides: GuideAdvisor | None = None,
                 trailblazer: str = "", guide: Guide | None = None,
                 on_memories_injected: Callable[[list[str]], None] | None = None, resume: bool = True):
        self.device = safety.GuardedDevice(device, self._before_input)
        self.difficulty = difficulty
        self.resume = resume           # 有未完成的对局时继续它;False 时先放弃并结算,再按设置开新局
        self.brain = brain
        self.trace = trace
        # 开拓者在商店、补给、角色详情里显示的是玩家自己取的名字,识别出来统一换成「开拓者」
        self._raw_ocr = Timed(ocr or Ocr())
        self.ocr = Aliased(self._raw_ocr, {trailblazer: "开拓者"})
        self.phases = PhaseTiming()   # 每一步程序时间按阶段拆开(设计文档 9.1)
        self._raw_ocr.phases = self.phases
        self.portraits = portraits
        self.on_companion = on_companion
        self.on_memories_injected = on_memories_injected
        self.log = log
        self.prepare_turns = prepare_turns
        self.settle_frames = settle
        self.ledger = RunLedger(difficulty=difficulty,
                                simple_items=equipment.simple_names() if equipment is not None else set())
        self.current: Current = getattr(trace, "current", None) or Current(None)   # 测试里的假 trace 没有对局目录
        self.episode: Episode | None = None
        self._ids = itertools.count(1)
        self._results: list[str] = []     # 上一组操作的执行结果,下一轮交给模型
        self._handoff: str = ""           # 备战被盖层面板打断时,带进新界面第一条消息的短交接
        self._vision_marks = {}
        self._zoom_region = None
        self._recheck = False                 # 模型要求复查:下一次识别阵容时和上一轮比
        self._settled = None                  # settle 最后比较的两帧(前一帧用来核对星级)
        self.equipment = equipment
        self.equipment_reader = equipment.reader(paths.templates_dir() / "equipment") if equipment else None
        self.prepare = PrepareExecutor(self.device, self.ocr, raw=self._raw, equipment=self.equipment_reader,
                                       before_ready=self._crystals_before_ready, capture=self.settle,
                                       open_crystals=self._open_crystals_on_request,
                                       on_shop_closed=self._on_shop_closed)
        self.prepare.before_deploy = self._stop_before_deploy
        self.prepare.hold = self._hold_action
        if hasattr(device, "hold"):
            device.hold = self._hold_input
        self.prepare.phases = self.phases
        self.prepare.roster = self._role_costs
        self.prepare.book = equipment
        self.prepare.positions = lambda: self._role_facts().positions
        self.prepare.guide_roles = lambda: (self._guide.final_names if self._guide is not None else set())
        self.prepare.trait_tiers = lambda trait, names: self._role_facts().tiers(trait, names)
        self._chimeras: dict[str, tuple[str, str]] = {}        # 这局读过详情的奇美拉:名字 →(效果, 连携效果)
        self._chimera_tried: set[tuple[str | None, str]] = set()  # 当前节点已试过点详情的奇美拉:(节点, 名字),防重复重试死循环
        self._script_tries = 0                                 # 读星核猎手剧本装备名单试过几次(整局最多 2 次)
        self._aha_tier: int | None = None                      # 读阿哈详情卡以来欢愉到过的最高档(升到更高档会开新格子,要重读)
        self._aha_failed: str | None = None                    # 详情卡没打开的节点(这个节点不再试)
        self.guides = guides
        self._guide: Guide | None = None                       # 模型挂上的攻略(guide 字段)
        self._assigned = guide                                 # 用户开局指定的攻略:一直挂着,模型换不了
        if guide is not None:
            self._guide = guide
            self.ledger.guide, self.ledger.guide_fixed = card(guide), True
        self._lookups: list[dict] = []                         # 模型查过、还没写进决策记录的资料
        if hasattr(brain, "lookup_handler"):
            brain.lookup_handler = self.lookup
        self._roles: list[str] = []                            # 最近一次认出的场上 + 备战席角色
        self._shop_names: list[str] = []                       # 最近一次读到的商店角色
        self._node: str | None = None
        self._board: list[Slot] | None = None
        self._last_screen = ""
        self._last_sig: set[str] = set()
        self._waits = 0
        self._quits = 0
        self.in_run = False  # 本次运行是否已经开局(用来区分上一局遗留的结算界面)
        self.entry = EntryNavigator()
        self._settlement_tries = 0
        self.outcome: str | None = None    # 整局结算页上认出的胜负:通关 / 失败
        self.final: dict = {}              # 对局结束时读到的胜负、剩余小队生命、对局评价、打到的节点(见 settlement_info)
        self._lineup_seen: dict | None = None      # 最后一次出战时的阵容、装备和羁绊(run_summary.lineup)
        self._guides_used: list[dict] = []         # 挂过的攻略,按顺序(id 为 None 是取消)
        self._companions: list[str] = []           # 详情页读到的奇遇伙伴名字
        self._plane_affixes: dict[str, list[str]] = {}   # 位面 → 敌人词条
        self.ended = False                 # 开局后到了整局结算(或之后的页面):对局到此结束,run() 停下
        self._leave_tries = 0              # 整局结算页的「下一步」点了几次
        self._leave_waits = 0              # 等「下一步」显示、等下一页出来一共等了几次(点一次清零)
        self._end_waits = 0                # 战斗结算页没读出「点击空白加速」时已经等了几次
        self._result_page: str | None = None
        self._result_tries = 0
        self._same = 0       # 连续几步在同一界面、画面几乎没变且做的不是等待
        self._marks: list[dict] = []  # 本步实际点击 / 拖拽的位置,给网页在截图上标出来
        self._stop: threading.Event | None = None              # 网页上的停止(战斗监视里也要随时能停)
        self._surveyed: str | None = None                      # 已经收集过节点的位面
        self._crystal_fails: dict[str, int] = {}               # 每个节点开晶矿连续没开成的次数(到 CRYSTAL_TRIES 就放过这个节点)
        self._crystal_full: tuple[str, int] | None = None      # (节点, 剩几个):备战席满了,晶矿里的角色放不下
        self._ready_checked: str | None = None                 # 出战前已经检查过晶矿的节点
        self._prep_settled: str | None = None                  # 回合开头的横幅和商店自动展开已经过去的节点
        self._forced: tuple[int, str, list[str]] | None = None  # 点开后关不掉的道具面板:(备战席几号, 道具名, 选项)
        self._ready_at = 0.0                                   # 上一次点出战的时间(之后的过场不问模型)
        self._opens: dict[str, int] = {}                       # 每个节点开过几次备战回合
        self._bounces = 0                                      # 预处理期间连续切换界面、未进入模型决策的步数
        self._hud_seen: tuple[str | None, int | None] = (None, None)   # (节点, 生命值):商店收起时读到的
        self._free_refresh: tuple[str | None, int | None] = (None, None)  # (节点, 免费刷新次数):商店展开时读到的(跨节点保留)
        self._details: dict[str, int] = {}                     # 每个节点点开看过几张认不出的卡
        self._costs: dict[str, set[int]] | None = None         # 角色名 → 费用(星神★阿哈有 4、5、7 费三个版本)
        self._rail: dict[str, int] = {}                        # 每个节点在开拓商店界面停了几步
        self._rail_launched: set[str] = set()                  # 已经免费启动过星穹列车的节点
        self._survey_tries: dict[str, int] = {}                # 每个位面试过几次收集节点
        self._companion_tries = 0                              # 读奇遇伙伴试了几次
        self._companion_done = False                           # 本局的奇遇伙伴已经读过(只读一次)
        self._env_waited = False                               # 投资环境选择的开场特效等过了
        self._env_left = ENV_REFRESHES                         # 投资环境还能刷新几次(程序记,不识别)
        self._env_titles: list[str] | None = None              # 投资环境第一次看到的三张卡(换了就是刷新过)
        self.affixes = AffixBook()                             # 敌人词条库(边点边存)
        self._affixes: list[tuple[str, str]] = []              # 本局读到的敌人词条
        self._difficulty_tries = 0                             # 程序自动选难度试了几次
        self._difficulty_set = False                           # 这局经过难度界面、程序选好了难度
        self._abandons = 0                                     # 放弃已有对局点了几次
        self._difficulty_llm = 0                               # 交给模型后在难度界面走了几步
        self._notice = ""                                      # 反射层处理掉的、下一个备战回合要告诉模型的事
        self._spotlight_opened: set[str] = set()               # 程序已经替模型打开过「选择主角」的节点
        self._mentor_until = 0.0                              # 从师光环后的过渡备战画面等待截止时间
        self._facts: situation.RoleFacts | None = None         # 角色 → 羁绊、羁绊档位(局面要点用)
        self._last_hud = None                                  # 最近一次读到的备战数字
        self._latest_hp: tuple[int, str] | None = None         # 最近一次有来源的小队生命读数 (值, 来源说明)
        self._latest_gold: tuple[int, str] | None = None       # 最近一次有来源的金币读数 (值, 来源说明)
        self._items = []                                       # 最近一次认出的道具栏(vision.items.Item)
        self._items_cache = []                                 # 商店收起时完整认出的道具栏(商店展开遮住第 3 格起时沿用)
        self._privilege_role: str | None = None
        self._survey_waits: dict[str, int] = {}                # 节点 → 等界面静下来收集节点等了几轮
        self._shop_waits: dict[str, int] = {}                  # 节点 → 开场动画期间商店打不开、等了几轮
        self._macro_detail: dict = {}                          # 固定流程这一步读到的详情(词条、伙伴),写进记录
        self._trial: dict[str, bool] = {}                      # 这局见过的角色 → 是不是试用(卡面标签)
        self._ready_facts = ""                                 # 出战时的客观数字,战斗结束后写进本局经历
        # 战斗那一行先暂存,读到结算页的胜负和小队生命后一起写进本局经历(经历只追加,写下就不改)
        self._battle_pending: tuple[str, str, int | None] | None = None   # (节点, 战斗小结, 战前小队生命)
        self._outcome: tuple[str | None, int | None] = (None, None)       # 结算页读到的(胜负, 小队生命)
        self._after: tuple[str, str | None, int | None, str] | None = None   # 最近一场战斗:(节点, 胜负, 战后小队生命, 明细)
        # 输掉的那场在结算页点开「小队生命值结算说明」读的明细(None = 没读;读过没读出是空表)
        self._hp_detail: list[HpChange] | None = None
        self._damage: str | None = None       # 结算页「数据统计」面板算出的伤害占比(None = 没读)
        self._insurance: str | None = None    # 保险机制在哪个节点触发的(明细里出现「保险机制」那一行)
        self._insurance_unsure = False        # 有输掉的一场明细没读出、又可能触发了保险(战后 1 血或血量没读出)
        self._from_start = False              # 这一局是不是从开局一直看下来的(接着打的旧局不知道保险用过没有)
        # 每一步的耗时统计(记进 steps.jsonl 的 timing,报表按节点汇总程序自己花的时间)
        self._step_started = 0.0
        self._pause_mark = 0                                  # 这一步开始时暂停过几次
        self._ocr_mark = (0, 0.0)                              # 这一步开始时 OCR 的累计次数和用时
        self._settle_stats = [0, 0.0]                          # 这一步等画面静止的次数和用时
        self._step_wall = 0.0                                  # 这一步开始的墙上时间(time.time())
        self._model_at: float | None = None                    # 这一步开始问模型的时刻(距这一步开始的秒数)
        self._action_times: list[list] = []                    # 这一步每个操作 [类型, 用时秒, 开始时刻(距这一步开始的秒数)]
        trace.stamp = self._stamp_timing

    # ---------------------------------------------------------------- 截图

    @measured("settle")
    def settle(self):
        """等画面稳定再返回(过场动画、界面切换中途不识别),最多比 STABLE_TRIES 次,一直在动(战斗)就用最后一帧。

        比的是整屏平均差。曾按九宫格里变化最大的一块判断、连续 3 次稳定、最多等 18 秒(为了等升星动画),
        结果乱流格这类一直在闪的局部光效(位置每个节点随机)让每次截图都等满 18 秒,备战的固定流程也因此被跳过
        (2026-11-17 实机)。现在照 trail-cli 的思路:截图为准,局部动画造成的误读由读星级时的两帧核对
        (board.confirm_stars,用这里留下的前一帧)和模型的 recheck 兜底。"""
        started = time.monotonic()
        try:
            return self._settle()
        finally:
            self._settle_stats[0] += 1
            self._settle_stats[1] += time.monotonic() - started

    @measured("sleep")
    def _sleep(self, seconds: float) -> None:
        """可被 stop 立刻打断的等待(测试 monkeypatch 了 time.sleep 时仍走 time.sleep)。"""
        if self._stop is not None and time.sleep is _REAL_SLEEP:
            if self._stop.wait(seconds):
                raise UserInterrupt("已停止")
            return
        time.sleep(seconds)
        if self._stop is not None and self._stop.is_set():
            raise UserInterrupt("已停止")

    def _grab(self):
        with self.phases.during("grab"):
            return self.device.grab()

    def _checked_screen(self, image: Image.Image) -> tuple[str, list[TextBox]]:
        """只查完整的游戏画面。先看原文,避免玩家名恰好和「商城」等标题相同。"""
        boxes = self._raw_ocr(image)
        screen = self.screen_of(image, boxes)
        reason = safety.check(screen, image, boxes, in_run=self.in_run)
        if reason:
            raise safety.SafetyStop(reason, screen, image, boxes)
        return screen, self.ocr.resolve(boxes)

    def _before_input(self) -> None:
        # 模型思考、等动画、上一次操作都可能让画面变掉,不能沿用这一步开头的安全判断。
        self._hold_input()
        self._checked_screen(self._grab().image)

    def _settle(self):
        frame = self._grab()
        self._settled = None
        if not self.settle_frames:
            return frame
        for _ in range(STABLE_TRIES):
            if self._stop is not None and self._stop.is_set():
                raise UserInterrupt("已停止")
            time.sleep(STABLE_GAP)
            nxt = self._grab()
            if frame_diff(frame.image, nxt.image) < STABLE_DIFF:
                self._settled = (frame, nxt)
                return nxt
            frame = nxt
        return frame

    def _begin_timing(self) -> None:
        self._step_started = time.monotonic()
        self._step_wall = time.time()
        self._held_mark = self._held_s()
        self._pause_mark = getattr(self._stop, "pauses", 0)
        self._model_at = None
        self._ocr_mark = (self._raw_ocr.calls, self._raw_ocr.seconds)
        self._ocr_hits = self._raw_ocr.hits
        self._settle_stats = [0, 0.0]
        self._action_times = []
        self.phases.clear()

    # ---------------------------------------------------------------- 暂停(设计文档 7.1)

    def _paused(self) -> bool:
        return bool(getattr(self._stop, "paused", False))     # 命令行开的局用普通 Event,不能暂停

    def _held_s(self) -> float:
        return getattr(self._stop, "held_s", 0.0)

    def _hold(self) -> None:
        """暂停了就停在这里,直到继续;暂停中点了停止时抛 UserInterrupt。"""
        if not self._paused():
            return
        self.log("对局已暂停")
        with self.phases.during("paused"):
            self._stop.hold()
        if self._stop.is_set():
            raise UserInterrupt("已停止")
        self.log("对局继续")

    def _hold_action(self, given: list[TextBox] | None) -> str | None:
        """模型给的操作,每做一个之前问一声:暂停了就停住。继续后画面和暂停前一样时返回 None 接着做;
        不一样(暂停期间有人动过游戏)时返回说明,剩下的操作不做,重新看局面。
        given 是模型决策时的画面文字,做第一个操作之前给;之后的操作和刚停住时的画面比。
        模型还在想的时候暂停又继续过的,做第一个操作之前也比一次。"""
        missed = given is not None and getattr(self._stop, "pauses", 0) != self._pause_mark
        if not self._paused() and not missed:
            return None
        before = given if given is not None else self.ocr(self.settle().image)
        self._hold()
        if same_view(before, self.ocr(self.settle().image)):
            return None
        self.log("暂停期间画面变了,剩下的操作不做,重新看局面")
        return HELD_CHANGED

    def _hold_input(self) -> None:
        """每次键鼠操作之前(device.hold):一个操作做到一半也能停住。继续后画面没变就从原处接着做,变了抛 ViewChanged。"""
        if not self._paused():
            return
        before = self.ocr(self._grab().image)
        self._hold()
        if not same_view(before, self.ocr(self.settle().image)):
            self.log("暂停期间画面变了,手上的操作不接着做,重新看局面")
            raise ViewChanged(HELD_CHANGED)

    def _stop_at(self, boundary: str, *, boss: bool = False) -> bool:
        """预约停止(设计文档 7.1):到了预约的边界就 set 停止信号,返回 True;没预约、普通 Event 返回 False。"""
        reach = getattr(self._stop, "reach", None)
        if reach is None or not reach(boundary, boss=boss):
            return False
        self.log(self._stop.describe())
        return True

    def _stop_before_deploy(self) -> str | None:
        """备战执行器点「出战」之前问一声;预约了出战前停止就不点,返回说明。"""
        return self._stop.describe() if self._stop_at("prepare") else None

    def _stop_on_new_plane(self, node: str | None) -> bool:
        reach = getattr(self._stop, "reach_plane", None)
        if reach is None or not node or not reach(node.split("-")[0]):
            return False
        self.log(self._stop.describe())
        return True

    def _shot(self, n: int, image) -> str:
        with self.phases.during("shot"):
            return self.trace.shot(n, image)

    def _since_step(self) -> float:
        """距这一步开始的秒数(墙上时钟,和录像对齐用)。"""
        return round(time.time() - self._step_wall, 2)

    def _stamp_timing(self, record: dict) -> None:
        """写记录前补上这一步的耗时:整步、模型、战斗,剩下的算程序自己的;另记识别、等画面静止的次数和用时,
        以及每个操作的用时。提速前后对比用(2026-11-20:一局 108 分钟里备战回合的程序部分占了 25 分钟)。
        另记这一步开始的本地时间(带日期、毫秒、时区)、开始问模型和每个操作开始的时刻(距这一步开始的秒数):
        录像是手动开的,按 OBS 日志里「Recording Start」的时刻换算到录像里的位置(2026-11-24)。"""
        if not self._step_started or "timing" in record or "step" not in record:
            return
        paused = self._held_s() - self._held_mark      # 停住的时间不算进这一步的用时
        total = time.monotonic() - self._step_started - paused
        # 模型这一轮的全部请求(查资料、输出无效重问的几次也算);只记 latency_s 时这几次被算成了程序的
        # (2026-11-20 那局「程序」34.7 分里有 23.6 分其实是这些请求)
        decision = record.get("decision") or {}
        model = float(decision.get("model_s") or decision.get("latency_s") or 0)
        battle = float((record.get("battle") or {}).get("seconds") or 0)
        record["timing"] = {
            "total": round(total, 2), "model": round(model, 2), "battle": round(battle, 2),
            "program": round(max(0.0, total - model - battle), 2),
            "ocr": [self._raw_ocr.calls - self._ocr_mark[0], round(self._raw_ocr.seconds - self._ocr_mark[1], 2)],
            "settle": [self._settle_stats[0], round(self._settle_stats[1], 2)],
            "actions": self._action_times,
            "start": datetime.fromtimestamp(self._step_wall).astimezone().isoformat(timespec="milliseconds"),
        }
        if paused > 0:
            record["timing"]["paused"] = round(paused, 2)
        if self._model_at is not None:
            record["timing"]["model_at"] = self._model_at
        hits = self._raw_ocr.hits - getattr(self, "_ocr_hits", 0)
        if hits:
            record["timing"]["ocr_hits"] = hits   # 同样的像素直接用了上次的识别结果(不算进 ocr 的次数和用时)
        phases = self.phases.snapshot()
        phases.pop("paused", None)
        if phases:
            record["timing"]["phases"] = phases

    def _earlier(self, image) -> Image.Image | None:
        """settle 返回 image 时,比它早 STABLE_GAP 截的那一帧(核对星级用)。"""
        if self._settled is not None and self._settled[1].image is image:
            return self._settled[0].image
        return None

    # ---------------------------------------------------------------- 执行

    @staticmethod
    def _text_at(x: float, y: float, boxes: list[TextBox]) -> str | None:
        return next((b.text for b in boxes if abs(b.x - x) <= max(b.w / 2, 0.012)
                     and abs(b.y - y) <= max(b.h / 2, 0.012)), None)

    def _deploy_click(self, label: str | None) -> bool:
        """备战界面上点击落在「出战」按钮上:不点,让模型用 ready(出战前要核对晶矿、上场人数和停止预约)。"""
        return self._last_screen == "prepare" and (label or "").strip() == "出战"

    def _wait_lit(self, button: TextBox) -> None:
        """选项界面上选完紧接着点「确认」:选中有动画,按钮还灰着时点了没用(2026-12-18 那局 2-3 补给多花一轮)。
        按钮亮了再点,最多等一会儿,等不到也照点(结果看新截图)。只管选项界面。"""
        if self._last_screen not in CHOICE_SCREENS:
            return
        for _ in range(LIT_TRIES):
            if lit(self._grab().image, button):
                return
            time.sleep(0.2)

    def _raw(self, a: Action, boxes: list[TextBox]) -> str:
        """执行一个坐标类操作,返回结果说明。"""
        if a.mark is not None:
            mark = self._vision_marks.get(a.mark)
            if mark is None:
                return f"{action_text(a)}:当前截图没有这个标号,没有执行"
            if a.type in ("click", "inspect") and self._deploy_click(mark.label):
                return f"{action_text(a)}:{DEPLOY_BY_READY}"
            if a.type == "click" and (mark.label or "").strip() in CONFIRM_TEXTS:
                self._wait_lit(TextBox(mark.label, mark.x, mark.y, 0.0, 0.0, 1.0))
            if a.type == "inspect":
                if a.mode == "click":
                    self.device.click(mark.x, mark.y)
                else:
                    self.device.move(mark.x, mark.y)
                time.sleep(1.0)
                return f"{action_text(a)}:{mark.label},说明见新截图和识别结果"
            a = a.model_copy(update={"x": mark.x, "y": mark.y})
        if a.type == "inspect":
            # 没有标号的地方(角色、阿哈面板、羁绊图标)按坐标查看(2026-11-19 报告 C1:原来只认标号)
            if a.mode == "click":
                if self._deploy_click(self._text_at(a.x, a.y, boxes)):
                    return f"{action_text(a)}:{DEPLOY_BY_READY}"
                self.device.click(a.x, a.y)
            else:
                self.device.move(a.x, a.y)
            time.sleep(1.0)
            return f"{action_text(a)}:说明见新截图和识别结果"
        if a.type == "zoom":
            self._zoom_region = a.region
            return action_text(a)
        if a.type == "recheck":
            self._recheck = True
            time.sleep(RECHECK_WAIT)
            return "复查:已等动画放完,重新截图识别,结果见新的局面"
        if a.type == "click_text":
            matches = [b for b in boxes if b.text == a.text] or [b for b in boxes if a.text and a.text in b.text]
            if len(matches) <= a.nth:
                return f"{action_text(a)}:界面上没找到这段文字"
            b = matches[a.nth]
            if self._deploy_click(b.text):
                return f"{action_text(a)}:{DEPLOY_BY_READY}"
            if b.text in CONFIRM_TEXTS:
                self._wait_lit(b)
            self._remember_choice(float(b.x), float(b.y), boxes)
            self.device.click(b.x, b.y)
            self._marks.append({"type": "click", "x": float(b.x), "y": float(b.y)})
        elif a.type == "click":
            if self._deploy_click(self._text_at(a.x, a.y, boxes)):
                return f"{action_text(a)}:{DEPLOY_BY_READY}"
            chosen = self._remember_choice(a.x, a.y, boxes)
            self.device.click(a.x, a.y)
            self._marks.append({"type": "click", "x": a.x, "y": a.y})
            target = chosen or next((b.text for b in boxes if abs(b.x - a.x) <= max(b.w / 2, 0.012)
                           and abs(b.y - a.y) <= max(b.h / 2, 0.012)), None)
            if target:
                time.sleep(ACTION_GAP)
                return f"点击「{target}」"
        elif a.type == "drag":
            fixed = next((s for x, y in ((a.x, a.y), (a.x2, a.y2))
                          if (s := self._slot_at(x, y)) is not None and s.name in FIXED_UNITS), None)
            if fixed is not None:
                return f"{fixed.name}是后台固定单位,不能拖动或换位,没有执行"
            if self.episode is not None and self.episode.screen == "spotlight_choice" and self._board:
                if abs(a.x2 - 0.5) < 0.04 and abs(a.y2 - 0.407) < 0.06:
                    coords = {"front": ((0.417, 0.474, 0.528, 0.583), 0.574),
                              "back": ((0.370, 0.422, 0.474, 0.528, 0.583, 0.630), 0.700)}
                    for slot in self._board:
                        if slot.zone in coords:
                            xs, y = coords[slot.zone]
                            if slot.index < len(xs) and abs(a.x - xs[slot.index]) < 0.025 and abs(a.y - y) < 0.04:
                                self.episode.spotlight_role = slot.name or "角色未识别"
            from_item_bar = a.x >= ITEM_BAR[0] and ITEM_BAR[1] <= a.y <= ITEM_BAR[2]
            item = None
            if from_item_bar:
                self._privilege_role = None
                item = self._item_at(self._items, a)
                if item is None:
                    item = self._item_at(read_items(self._grab().image), a)
            # seconds:拖到目标后按住几秒再松开(黄金大饭店把角色拖到白厄身上要按住约 5 秒才喂食,维护者 2026-11-18)
            self.device.drag(a.x, a.y, a.x2, a.y2, duration=0.8, hold=min(a.seconds or 0.0, 15.0))
            if hasattr(self.device, "move"):
                self.device.move(*REST)   # 指针停在卡上卡面会抬起,下一眼读卡不准
            self._marks.append({"type": "drag", "x": a.x, "y": a.y, "x2": a.x2, "y2": a.y2})
            if from_item_bar:
                self._items_cache = []    # 消耗后道具栏可能位移,清掉旧缓存等下一次商店收起时重读
                time.sleep(ACTION_GAP)
                return self._used_item(a, item)
        elif a.type == "scroll":
            x, y = (a.x if a.x is not None else 0.5), (a.y if a.y is not None else 0.5)
            self.device.scroll(x, y, a.notches or -3)
            self._marks.append({"type": "scroll", "x": x, "y": y})
        elif a.type == "key":
            self.device.key(a.key)
        elif a.type == "wait":
            self._sleep(min(a.seconds or 3, 60))
        else:
            return f"{action_text(a)}:这里不能用"
        time.sleep(ACTION_GAP)
        return action_text(a)

    @staticmethod
    def _item_at(items, a: Action):
        return next((it for it in items if abs(it.x - a.x) < 0.02 and abs(it.y - a.y) < 0.035), None)

    def _slot_at(self, x: float, y: float) -> Slot | None:
        """按当前商店开合状态找 (x, y) 对应的棋盘格子(商店收起后 self._board 里留的可能是展开态坐标)。"""
        if not self._board:
            return None
        layout = {(s.zone, s.index): s for s in board_slots(self.prepare.shop, self.prepare.counts)}
        by_key = {(s.zone, s.index): s for s in self._board}
        for key, pos in layout.items():
            if abs(pos.x - x) < 0.03 and abs(pos.y - y) < 0.05 and key in by_key:
                return by_key[key]
        return next((s for s in self._board if abs(s.x - x) < 0.03 and abs(s.y - y) < 0.05), None)

    def _used_item(self, a: Action, item) -> str:
        """从右上角道具栏拖出了道具:说清拖的是什么、拖到了谁身上;会动装备的道具让程序记的穿戴作废。"""
        slot = self._slot_at(a.x2, a.y2)
        target = slot if slot is not None and slot.name and not slot.empty else None
        what = f"道具「{item.name}」" if item else "道具栏里的道具(没认出是哪个)"
        onto = f"{ZONE_NAMES.get(target.zone, target.zone)}{target.index + 1}号 {target.name}" if target else \
            f"({a.x2:.3f},{a.y2:.3f})"
        text = f"把{what}拖到 {onto}"
        if item is None or item.id == PRIVILEGE_CARD:
            if privilege_panel(self.ocr(self.settle().image)):
                self._privilege_role = target.name if target else None
                return "已打开特权赋予卡的装备选择框，尚未强化"
            if item is not None:
                self._privilege_role = target.name if target else None
                return text + "；未见强化选择框，请核对新局面"
        if item is None or item.id in GEAR_ITEMS:
            # 拆装扳手、冶金炉会取下或重掷装备:拖到谁身上就清掉谁的记录,看不出是谁就全部作废。
            # 拖到装备栏里的装备上时只改那一件,角色身上的不变
            if target is None and in_equipment_bar(a.x2, a.y2):
                return text + "(结果看新截图)"
            self.ledger.unequip(target.name if target and item is not None else None)
            text += ";程序记的这名角色的装备已清掉,以截图为准" if target and item is not None else \
                ";程序记的角色装备已全部清掉,以截图为准"
        return text + "(结果看新截图)"

    def _privilege_actions(self, actions: list[Action]) -> list[str]:
        """只执行强化面板内的操作；面板一关闭就核对装备栏，不沿用旧编号。"""
        results = []
        for a in actions:
            frame = self.settle()
            boxes = self.ocr(frame.image)
            if not privilege_panel(boxes):
                results.append("特权选择框已不在当前画面，先看新局面")
                break
            if a.type in ("wait", "zoom", "recheck") or (a.type == "inspect" and a.mode != "click"):
                results.append(self._raw(a, boxes))
                continue
            if a.type not in ("click", "click_text", "inspect"):
                results.append("特权选择框打开时只能选择或查看装备，不能执行备战操作")
                break
            options = privilege_options(boxes)
            confirm = privilege_confirm(boxes)
            if a.type == "click_text":
                buttons = [b for b in boxes if b is confirm or b in options or (
                    b.text == "查看详情" and 0.19 <= b.x <= 0.87 and 0.34 <= b.y <= 0.40)]
                matches = [b for b in buttons if b.text == a.text] or [b for b in buttons if a.text in b.text]
                if len(matches) <= a.nth:
                    results.append(f"特权选择框里没找到「{a.text}」")
                    break
                b = matches[a.nth]
                x, y = b.x, b.y - 0.10 if b in options else b.y
            elif a.mark is not None:
                mark = self._vision_marks.get(a.mark)
                if mark is None:
                    results.append("当前截图没有这个标号")
                    break
                x, y = mark.x, mark.y
            else:
                x, y = a.x, a.y
            is_confirm = 0.65 <= x <= 0.89 and 0.43 <= y <= 0.58
            if is_confirm and a.type == "inspect":
                results.append("查看装备不会执行「确认选择」，请单独用点击确认")
                break
            if not is_confirm and not (0.18 <= x <= 0.88 and 0.11 <= y <= 0.40):
                results.append("没有点击：目标在特权选择框外")
                break
            reader = self.equipment_reader
            before = reader.read(frame.image) if is_confirm and reader else []
            results.append(self._raw(Action(type="click", x=x, y=y), boxes))
            after = self.settle()
            screen = self.screen_of(after.image, self.ocr(after.image))
            if screen == "privilege_choice":
                if is_confirm:
                    results.append("特权选择框仍在，未确认强化")
                    break
                continue
            role, self._privilege_role = self._privilege_role, None
            if is_confirm:
                current = reader.read(after.image) if reader and screen == "prepare" else []
                seen = Counter(family(i.name) for i in before if i.name and i.privileged)
                added = Counter(family(i.name) for i in current if i.name and i.privileged) - seen
                names = {family(b.text) for b in options}
                if sum(added.values()) == 1 and (not names or next(iter(added)) in names):
                    name = next(iter(added))
                    if role:
                        self.ledger.unequip(role, item=name)
                    slots = "、".join(f"{i.index}号" for i in current if i.name and family(i.name) == name and i.privileged)
                    results.append(f"{name}·特权已回到装备栏（同名特权装备所在格：{slots}），尚未穿戴")
                else:
                    results.append("特权选择框已关闭，未能核实成品所在格；请核对新装备栏，成品不会自动穿戴")
                if screen == "prepare" and self.episode is not None:
                    self.episode.max_turns = max(self.episode.max_turns, self.episode.turns + 1)
            break
        return results

    def _remember_choice(self, x: float, y: float, boxes) -> str | None:
        ep = self.episode
        kind = {"environment_choice": "portals", "strategy_choice": "augments", "spotlight_choice": "spotlights"}.get(ep.screen if ep else "")
        index = getattr(self.brain, "index", None)
        if not kind or index is None or not 0.18 < y < 0.82:
            return None
        under = [b for b in boxes if abs(b.x - x) <= max(b.w / 2, 0.012) and abs(b.y - y) <= max(b.h / 2, 0.012)]
        if any(re.search(r"刷新|确认|返回|放弃|跳过", b.text) for b in under):
            return None   # 卡片下面的「刷新」等按钮:不是选卡(Codex 2026-11-16:点刷新被记成选了「白银投资」)
        if paired_investment(boxes, ep.screen):
            if y >= 0.70:
                return None
            column = min(range(3), key=lambda i: abs(PAIRED_INVEST_X[i] - x))
            columns = (0,) if column == 0 else (1, 2)
            picked = []
            for i in columns:
                names = [b for b in boxes if PAIRED_INVEST_TITLE_Y[0] <= b.y <= PAIRED_INVEST_TITLE_Y[1]
                         and abs(b.x - PAIRED_INVEST_X[i]) < 0.10]
                entities = [e for b in names for e in index.by_name.get(b.text, []) if e.kind == kind]
                if entities:
                    picked.append(entities[0])
            if picked:
                name = "、".join(e.name for e in picked)
                text = "\n".join(f"{e.name}:{e.text}" for e in picked)
                if len(picked) < len(columns):
                    text += "\n右侧另一张策略名称没认出,以截图为准。"
                ep.chosen[kind] = (name, text)
                return name
            return None
        candidates = []
        for box in boxes:
            if not 0.18 < box.y < 0.65 or abs(box.x - x) > 0.16:
                continue
            for entity in index.by_name.get(box.text, []):
                if entity.kind == kind:
                    candidates.append((abs(box.x - x) + abs(box.y - y) * 0.1, entity))
        if candidates:
            entity = min(candidates, key=lambda p: p[0])[1]
            ep.chosen[kind] = (entity.name, entity.text)
            return entity.name
        return None

    @measured("execute")
    def execute(self, actions: list[Action], boxes: list[TextBox], progress: Progress | None = None) -> list[str]:
        results = []
        for i, a in enumerate(actions):
            why = self._hold_action(boxes if i == 0 else None) if progress is not None else None   # 只管模型给的操作
            if why:
                results.append(why)
                progress.skip_rest()
                self._held_turn()
                break
            started = time.monotonic()
            at = self._since_step()
            if progress is not None:
                progress.start(i)
            try:
                results.append(self._raw(a, boxes))
                if progress is not None:
                    progress.end(i, results[-1])
            except ViewChanged as e:
                results.append(f"{action_text(a)}:没做完;{e}")
                if progress is not None:
                    progress.end(i, results[-1], failed=True)
                    progress.skip_rest()
                    self._held_turn()
                break
            except UserInterrupt:
                raise
            except Exception as e:  # noqa: BLE001 - 单个操作失败记录下来,交给下一步重新判断
                results.append(f"{action_text(a)}:失败({e})")
                if progress is not None:
                    progress.end(i, results[-1], failed=True)
            finally:
                self._action_times.append([a.type, round(time.monotonic() - started, 2), at])
        return results

    # ---------------------------------------------------------------- 局面识别

    def _board_at(self, image, hud) -> list | None:
        """只认阵容(商店收起时的画面),出战时用;认不出就返回 None,沿用回合开头的。"""
        if self.portraits is None:
            return None
        try:
            return self.portraits.read(image, shop_open=False, back_hint=back_hint(hud.level, hud.deployed))
        except Exception as e:  # noqa: BLE001 - 认不出就照旧
            self.log(f"出战前认阵容出错:{type(e).__name__}: {e}")
            return None

    @measured("perceive")
    def _await_camera(self, n: int, frame, boxes: list[TextBox]) -> tuple | None:
        """认阵容前确认镜头已经到位:刚进备战时商店自动弹开,镜头要过一会儿才拉远,这时格子还在收起时的位置,
        按展开的坐标认会整排错位(把佩佩认成开拓者,星级也读错)。区域标题不在该在的高度就等一等再截。
        没等(本来就对得上或没读到标题)返回 None;等过了返回新的(画面, 文字),等满还没到位也用最后一眼。"""
        if camera_matches(boxes, self.prepare.shop_now(boxes)) is not False:
            return None
        deadline = time.monotonic() + CAMERA_WAIT
        while True:
            self._sleep(0.3)
            frame = self._grab()
            now, boxes = self._checked_screen(frame.image)
            if now != "prepare":
                return frame, boxes
            if camera_matches(boxes, self.prepare.shop_now(boxes)) is not False:
                return frame, boxes
            if time.monotonic() >= deadline:
                self.log(f"[{n}] 镜头一直没和商店开合对上,按最后一眼识别")
                return frame, boxes

    def perceive(self, image, boxes: list[TextBox], node: str | None) -> tuple[str, dict, list[str]]:
        """备战界面:读数字、阵容和商店。返回(给模型的文字, 记进记录的结构, 认出的角色名)。"""
        hud = read_hud(image, boxes, self.ocr, node=node)
        # 商店展开时生命值和上场人数被挡住:用商店收起时读到的(上场人数在上下场、出售后由程序跟着改)
        seen_node, seen_hp = self._hud_seen
        if hud.hp is None and seen_node == node:
            hud.hp = seen_hp
        if hud.deployed:
            self.prepare.deployed = hud.deployed
            self.prepare.deployed_stale = False
        else:
            self.prepare.deployed_stale = True
            if seen_node == node:
                hud.deployed = self.prepare.deployed
        state: dict = {"hud": hud.as_dict()}
        nxt = next_node(node) if node else None
        nxt_brief = self.ledger.node_brief(nxt)
        lines = [hud.text(node_info=self.ledger.node_brief(node),
                          next_info=f"{nxt}({nxt_brief})" if nxt and nxt_brief else "")]
        if hud.hp is None and self._after is not None and self._after[2] is not None:
            # 顶部血量没读出来(2026-11-21 那局 3-2):不能让模型连自己剩几血都不知道
            lines[0] += f",小队生命 认不出(上一场 {self._after[0]} 结算后是 {self._after[2]})"
        if self.insurance_text():
            lines[0] += f",{self.insurance_text()}"
        forced = forced_panel_text(boxes, self._forced)
        if forced:
            lines.append(forced)
        else:
            self._forced = None
        names: list[str] = []
        shop = self.prepare.shop_now(boxes)
        free_refresh: int | None = None
        free_refresh_stale = False
        cards: list = []
        if shop:
            free = free_refreshes(boxes)
            if free is not None:
                self._free_refresh = (node, free)
                free_refresh = free
            else:
                seen_node, seen_free = self._free_refresh
                if seen_free is not None:
                    free_refresh = seen_free
                    free_refresh_stale = seen_node != node
            cards = read_shop(boxes)
            gear = set(self.equipment.by_name) if self.equipment is not None else set()
            known = set(self._role_costs()) | {"开拓者"} | gear     # 商店里的装备卡是阿哈装备,读错了也按装备名纠正
            if known and any(name and name not in known and not aha_card(name) for _, name, _ in cards):
                try:
                    cards = reread_names(image, cards, self.ocr, known)
                except Exception as e:  # noqa: BLE001 - 重读不了就照整屏识别的给
                    self.log(f"重读商店名字出错:{type(e).__name__}: {e}")
            if any(name and price is None for _, name, price in cards):
                try:
                    prices = read_prices(image, self.ocr)
                except Exception as e:  # noqa: BLE001 - 价格读不出就照旧不给
                    prices = {}
                    self.log(f"读商店价格出错:{type(e).__name__}: {e}")
                cards = [(i, name, price if price is not None else (prices.get(i) if name else None))
                         for i, name, price in cards]
            cards = check_prices(cards, self._role_costs())
            self._shop_names = [name for _, name, _ in cards if name]
            trial = trial_slots(boxes)
            self._note_roster({name: i in trial for i, name, _ in cards if name and not aha_card(name, gear)})
            lines.append("商店(从左到右;「2星」是价格为费用 3 倍的二星卡;[试用] 是账号里没有、给的试用版):"
                         + format_shop(cards, self._role_costs(), trial, gear))
        else:
            seen_node, seen_free = self._free_refresh
            if seen_free is not None and seen_free > 0:
                free_refresh = seen_free
                free_refresh_stale = seen_node != node
        if free_refresh is not None and free_refresh > 0:
            state["free_refreshes"] = free_refresh
        before, self._board = self._board, None
        if self.portraits is not None:
            if shop:
                learned = self.portraits.learn_from_shop(image, boxes)
                if learned:
                    self.log(f"从商店记下了立绘:{'、'.join(learned)}")
            board = self.portraits.read(image, shop_open=shop, back_hint=back_hint(hud.level, hud.deployed))
            self.prepare.counts = dict(self.portraits.counts)
            for s in board:
                if _is_item(s, boxes):
                    s.name, s.stars, s.score, s.halo, s.cost = "道具(可开启)", 0, max(s.score, 0.01), False, None
            earlier = self._earlier(image)
            if earlier is not None:
                confirm_stars(board, earlier, shop_open=shop)
            self._board = board
            state["board"] = [{"zone": b.zone, "index": b.index, "x": round(b.x, 3), "y": round(b.y, 3),
                               "name": b.name, "stars": b.stars, "score": round(b.score, 2), "cost": b.cost,
                               "halo": b.halo, "mark": b.mark, **({"stars_unsure": True} if b.stars_unsure else {})}
                              for b in board if not b.empty or b.mark]
            role_facts = self._role_facts()
            lines.append("阵容(格子编号从左到右、从 1 开始;「认不出」表示有角色但没认出是谁):\n"
                         + format_board(board, positions=role_facts.positions))
            if self._recheck:
                lines.append("复查结果(和上一轮识别比):" + recheck_diff(before, board))
            names = sorted({b.name for b in board if b.name and not b.name.startswith("道具")})
            if ("杨叔" in names and "佩佩" not in names
                    and re.search(r"(后台|固定|占位).{0,20}佩佩|佩佩.{0,20}(后台|固定|占位)", self.ledger.direction)):
                lines.append("当前后台固定单位按头像识别为「杨叔」;笔记中把它称作佩佩的判断与当前识别不一致,请核对并修正笔记。")
            self._roles = names
        self._recheck = False
        power = chimeras.energy(boxes)
        if power is not None:
            state["garden"] = {"energy": list(power)}
            lines.append(f"奇兽花园面板(左上):奇美能量 {power[0]}/{power[1]}"
                         + (",还没有奇美拉" if find(boxes, chimeras.NO_CHIMERA) else ""))
        try:
            self._items = self._read_items(image, shop_open=shop)
        except Exception as e:  # noqa: BLE001 - 道具栏认不出就不给
            self._items = []
            self.log(f"读道具栏出错:{type(e).__name__}: {e}")
        self.ledger.held = [it.name for it in self._items]
        if self._items:
            state["items"] = [{"slot": it.slot, "id": it.id, "name": it.name, "count": it.count, "score": it.score}
                              for it in self._items]
            lines.append(describe_items(self._items, shop_open=shop))
            for it in self._items:   # 每种道具第一次出现时附上官方说明(回合中途出现的直接写在这里)
                desc = (item_catalog().get(it.id) or {}).get("desc", "").replace("\n", "")
                if desc and self.ledger.add_entry(f"道具:{it.name}", f"- [道具] {it.name}:{desc}") \
                        and self.episode is not None:
                    lines.append(f"(新道具)【{it.name}】{desc}")
        bag_simple = False
        if self.equipment is not None and self.equipment_reader is not None:
            items = self.prepare.name_unknown(self.equipment_reader.read(image))
            self.prepare.bag_seen = [i.name for i in items]   # 模型按这一栏给编号;执行时装备栏变了就先停下
            bag_simple = any(i.name and self.equipment.category(i.name) == "简易装备" for i in items)
            state["equipment"] = [{"index": i.index, "name": i.name, "score": round(i.score, 2)} for i in items]
            # MCP 的常配装备随档案增量交付,不参与装备栏和截图标号的差分。
            roles = names if self.guides is not None else []
            endpoint = getattr(self.brain, "endpoint", None)
            if roles and endpoint and endpoint(role_of("prepare")).format == "external":
                self.ledger.add_equipment_stats(self.equipment.advice(roles))
                roles = []
            text, equip_names = self.equipment.describe(items, roles, self.ledger.items)
            lines.append(text)
            names = names + equip_names
            aha_lines = self._aha_lines(image, shop, items, cards)
            if aha_lines:
                lines.append(aha_lines)
        try:
            costs = self._role_costs()
            two = {slot for slot, name, price in cards if name and two_star(name, price, costs)}
            facts = situation.render(board=self._board, hud=hud, shop=cards, two_star=two, facts=self._role_facts(),
                                     front_slots=(self.prepare.counts or {}).get("front", 4),
                                     trial=self._trial, equipped=self.ledger.equipped,
                                     free_refresh=free_refresh, free_refresh_stale=free_refresh_stale,
                                     bag_simple=bag_simple, final=self.ledger.final_node(hud.node),
                                     facts_lines=self.ledger.facts)
            if facts:
                lines.append(facts)
        except Exception as e:  # noqa: BLE001 - 局面要点算错不影响模型照常决策
            self.log(f"局面要点出错:{type(e).__name__}: {e}")
        self._last_hud = hud
        src = f"{hud.node or node or '?'} 备战"
        self._note_vitals(hud.hp, hud.gold, src)
        if hud.level is not None:
            self.prepare.level = hud.level
        if node and not self.ledger.node(node).start:
            self.ledger.node(node).start = hud.text().replace(f"节点 {node},", "")
        return "\n".join(lines), state, names

    def _aha_lines(self, image, shop: bool, items: list, cards: list) -> str:
        """阿哈的装备格(本节点读到的详情卡),以及装备栏、商店里每件阿哈装备交给阿哈会和哪一格合成出什么。
        没有阿哈面板(欢愉没激活)时不写。"""
        card = self.prepare.aha
        if card is None or self.equipment is None or aha_view.aha_panel(image, shop) is None:
            return ""
        lines = ["阿哈的装备(点左上阿哈面板读到的详情卡,从左到右):" + aha_view.describe(card, self.equipment)]
        target = card.target(self.equipment)
        gear = set(self.equipment.by_name)
        offers = [(f"装备栏{i.index}号{i.name}", i.name) for i in items if i.aha and i.name]
        offers += [(f"商店第{slot}格{name}", name) for slot, name, _ in cards if aha_card(name, gear) == "阿哈装备"]
        if target is not None and target.name:
            made = []
            for where, name in offers:
                product = self.equipment.recipes.get(tuple(sorted((name, target.name))))
                if product:
                    made.append(f"{where} → 和{target.name}合成{product}")
            if made:
                lines.append("阿哈装备交给阿哈(equip 的 zone 写 aha)会和下一格合成:" + ";".join(made))
        elif offers:
            lines.append("阿哈开着的格子里没有还能合成的简易装备")
        return "\n".join(lines)

    def _role_facts(self) -> situation.RoleFacts:
        if self._facts is None:
            self._facts = situation.RoleFacts.load(paths.knowledge_db())
            if not self.ledger.simple_items and self._facts.simple_items:
                self.ledger.simple_items = set(self._facts.simple_items)
        return self._facts

    def _role_costs(self) -> dict[str, set[int]]:
        """角色名 → 费用,从知识库读一次(判断商店里的二星卡:价格是费用的 3 倍)。"""
        if self._costs is None:
            self._costs = {}
            db = paths.knowledge_db()
            if db.exists():
                try:
                    con = sqlite3.connect(db)
                    try:
                        for name, summary in con.execute("SELECT name, summary FROM roles"):
                            cost = json.loads(summary).get("cost")
                            if cost:
                                self._costs.setdefault(re.sub(r"[·•・]", "·", name), set()).add(int(cost))
                    finally:
                        con.close()
                except (sqlite3.Error, ValueError) as e:
                    self.log(f"读角色费用出错:{e}")
        return self._costs

    def _remember_hud(self, image, boxes: list[TextBox]) -> None:
        """商店收起时读一次生命值和上场人数,商店展开后(被挡住)沿用。"""
        hud = read_hud(image, boxes, self.ocr, node=self._node)
        if hud.hp is not None:
            self._hud_seen = (self._node, hud.hp)
        if hud.deployed:
            self.prepare.deployed = hud.deployed
            self.prepare.deployed_stale = False
            self._hud_seen = (self._node, hud.hp if hud.hp is not None else self._hud_seen[1])
        self._note_vitals(hud.hp, hud.gold, f"{hud.node or self._node or '?'} 备战")

    def _cache_items(self, image, *, shrink: bool = True) -> None:
        """商店收起时完整读一次道具栏并缓存,供商店展开(遮住第 3 格起)时沿用。

        shrink=False 用于不经 settle 的抓帧(例如主动开商店前那一瞬):允许新增第 3 格或更新前 2 格数量,
        但若商店刚好开始自动展开遮住第 3 格,不把已有缓存的第 3 格裁掉。
        """
        try:
            found = list(read_items(image, self.ocr))
            if not shrink and len(found) == SHOP_VISIBLE_SLOTS:
                found = merge_items(found, self._items_cache, shop_open=True)
            self._items_cache = found
        except Exception as e:  # noqa: BLE001 - 缓存失败不影响主流程
            self.log(f"缓存道具栏出错:{type(e).__name__}: {e}")

    def _on_shop_closed(self, image, boxes: list[TextBox], *, shrink: bool = True) -> None:
        self._remember_hud(image, boxes)
        self._cache_items(image, shrink=shrink)

    @measured("items")
    def _read_items(self, image, *, shop_open: bool) -> list:
        if not shop_open:
            found = list(read_items(image, self.ocr))
            self._items_cache = list(found)
            return found
        visible = list(read_items(image, self.ocr, SHOP_VISIBLE_SLOTS))
        merged = merge_items(visible, self._items_cache, shop_open=True)
        self._items_cache = list(merged)
        return merged

    @measured("inspect")
    def _identify_unknown(self, n: int, frame, boxes: list[TextBox]) -> tuple | None:
        """头像认不出的角色卡:点开看详情面板里的名字(M7A 的做法),把卡面存成这个角色的头像模板,之后直接认。
        只在商店收起、界面静止时做,每个节点最多 DETAIL_PER_NODE 张。返回最新的(画面, 文字);没做事返回 None。
        先按眼前这一帧看有没有认不出的卡,没有就不去收商店。"""
        node = self._node
        if self.portraits is None or not node or self._details.get(node, 0) >= DETAIL_PER_NODE:
            return None
        now = self.portraits.read(frame.image, shop_open=self.prepare.shop_now(boxes))
        if not any(not s.empty and s.name is None and not s.mark and not _is_item(s, boxes) for s in now):
            return None
        ready = self.ready_prepare()
        if ready is None:
            return None
        frame, boxes = ready
        board = self.portraits.read(frame.image, shop_open=False)
        unknown = [s for s in board if not s.empty and s.name is None and not s.mark and not _is_item(s, boxes)]
        for s in unknown[:DETAIL_PER_NODE - self._details.get(node, 0)]:
            self._details[node] = self._details.get(node, 0) + 1
            card = self.portraits.card_image(frame.image, s)
            where = slot_text(s.zone, s.index + 1)
            self.device.click(s.x, s.y)
            time.sleep(0.8)
            text = detail_name(self.ocr(self._grab().image), strict=True)   # 读错就把卡面记成别的角色,宁可不学
            rid = self.portraits.role_of(text) if text else None
            if rid:
                self.portraits.learn_card(card, rid)
                self.log(f"[{n}] {where}认不出,点开详情是「{self.portraits.names[rid]}」,记下了这张卡面")
            else:
                self.log(f"[{n}] {where}认不出,点开详情也没读到名字" + (f"(读到「{text}」)" if text else ""))
            for _ in range(2):                                  # 关掉详情:点左上角最边上的空白(M7A)
                self.device.click(*CLOSE_CORNER)
                time.sleep(0.6)
                frame = self._grab()
                boxes = self.ocr(frame.image)
                if detail_name(boxes) is None:
                    break
            if classify(boxes) != "prepare":
                break
        return frame, boxes

    # ---------------------------------------------------------------- 攻略和经验(模型自己查,2026-11-18 维护者定)

    def _set_guide(self, g: Guide | None) -> None:
        self._guide = g
        self._guides_used.append({"node": self._node, "id": g.id if g else None, "title": g.title if g else None})
        self.ledger.guide = card(g) if g else ""
        self.ledger.add(f"[{self._node or '开局'} 攻略] " + (f"挂上攻略 {g.code}「{g.title}」(主 C {'、'.join(g.carries)})"
                                                          if g else "取消了挂着的攻略"))

    def choose_guide(self, key: str, n: int) -> None:
        """模型在 guide 字段填的攻略编号(或标题):挂上,全文一直显示在当前状态里;填「无」取消。
        用户开局指定了攻略时不换。"""
        key = key.strip()
        if self._assigned is not None:
            if key.upper() != self._assigned.code:
                self.log(f"[{n}] 这局按指定的攻略 {self._assigned.code} 打,不换成「{key}」")
            return
        if key in ("无", "none", "None", ""):
            if self._guide is not None:
                self.log(f"[{n}] 模型取消了挂着的攻略")
                self._set_guide(None)
            return
        g = self.guides.find(key) if self.guides else None
        if g is None:
            self.log(f"[{n}] 找不到模型选的攻略:{key}")
            return
        if self._guide is None or g.id != self._guide.id:
            self.log(f"[{n}] 模型挂上攻略 {g.code}「{g.title}」")
            self._set_guide(g)

    def lookup(self, what: str, query: str) -> str:
        """lookup 工具查攻略、经验和装备资料。接口模型在一轮决策里调用
        (ScreenAgent.lookup_handler),外部 agent 通过 MCP 调用;查过的都记下来,写进下一条决策记录。"""
        out = self._lookup(what, (query or "").strip())
        self._lookups.append({"what": what, "query": query, "result": out})
        return out

    def _lookup(self, what: str, query: str) -> str:
        head = f"查{LOOKUP_NAMES.get(what, what)}:{query}"
        if what in ("guides", "guide", "equipment") and self.guides is None:
            return f"{head}:攻略没有开启(设置里关掉了,或知识库还没同步)"
        if what == "guides":
            found = self.guides.search(query, self._roles)
            if not found:
                return f"{head}:没有找到相关的攻略"
            return f"{head}:找到 {len(found)} 篇\n" + "\n".join(f"- {brief(g, self._roles)}" for g in found)
        if what == "guide":
            g = self.guides.find(query)
            return f"{head}\n{card(g)}" if g else f"{head}:没有这篇攻略(编号见查攻略的结果)"
        if what == "equipment":
            names = [w for w in re.split(r"[\s,,、;;]+", query) if w]
            lines = self.equipment.advice(names, top=5) if self.equipment else []
            return f"{head}\n" + "\n".join(lines) if lines else f"{head}:攻略的最终阵容里没有这些角色"
        if what == "recipe":
            if self.equipment is None:
                return f"{head}:装备知识库未同步"
            names = list(dict.fromkeys(w for w in re.split(r"[\s,，、;；]+", query) if w))
            if not names:
                return f"{head}:请填写装备成品名"
            lines = []
            for name in names:
                recipes = self.equipment.recipe(name)
                materials = " 或 ".join(f"{a} + {b}" for a, b in recipes)
                lines.append(f"- {name} = {materials}" if recipes else f"- {name}:知识库未收录合成配方")
            return f"{head}\n" + "\n".join(lines)
        if what == "memory":
            find = getattr(self.brain, "lookup_memory", None)
            return f"{head}\n{find(query)}" if find else f"{head}:没有经验库"
        if what in ("role", "trait"):
            kind = "roles" if what == "role" else "traits"
            names = list(dict.fromkeys(w for w in re.split(r"[\s,，、;；]+", query) if w))
            if not names:
                return f"{head}:请填写{'角色名' if what == 'role' else '羁绊名'}"
            idx = getattr(self.brain, "index", None)
            if idx is None:
                return f"{head}:知识库未加载"
            lines = []
            for name in names:
                try:
                    hits = idx.get(name, kind=kind)
                except TypeError:
                    hits = [e for e in idx.get(name) if e.kind == kind]
                if hits:
                    for e in hits:
                        body = e.render("full") if hasattr(e, "render") else e.text
                        lines.append(f"- {e.name}:{body}")
                else:
                    lines.append(f"- {name}:知识库未收录")
            return f"{head}\n" + "\n".join(lines)
        return f"{head}:不认识要查的内容"

    def _track_env_refresh(self, boxes: list[TextBox], n: int) -> None:
        """投资环境开局固定 1 次刷新(维护者 2026-11-18):三张卡里至少两张换了名字就当刷新过了。
        按卡名判断,不管模型是怎么点的刷新;只差一张可能是 OCR 读错,不算。"""
        titles = invest_titles(boxes, "environment_choice")
        if self._env_titles is None:
            if len(titles) >= 2:
                self._env_titles = titles
        elif self._env_left > 0 and sum(t not in self._env_titles for t in titles) >= 2:
            self._env_left = 0
            self.log(f"[{n}] 投资环境刷新过了:{'、'.join(self._env_titles)} → {'、'.join(titles)}")
            self._env_titles = titles

    @measured("inspect")
    def _peek_items(self, n: int, boxes: list[TextBox]) -> tuple | None:
        """备战席里没看过的道具(武装箱等)先点开看选项、不选:模型据此决定现在开还是留着凑配方。
        动过画面(收商店、点开道具)就返回最新的(画面, 文字),没动返回 None。"""
        if read_panel(boxes) is not None:
            return None                                # 有道具面板开着(聘用书要当场选):别再点别的道具
        here = item_slots(boxes)
        touched = False
        if any(i not in self.ledger.items for i in here):
            ready = self.ready_prepare()
            if ready is None:
                return None
            boxes, touched = ready[1], True
            here = item_slots(boxes)
        for index in list(self.ledger.items):
            if index not in here:
                self.ledger.items.pop(index)           # 已经开掉或挪走了
        if self.prepare.shop_now(boxes):
            return None
        from ..vision.board import slots

        layout = {s.index: s for s in slots(False) if s.zone == "bench"}
        result = PrepareResult()
        for index in here:
            if index in self.ledger.items or index - 1 not in layout:
                continue
            seen = self.prepare.peek(result, layout[index - 1].x, layout[index - 1].y, index)
            touched = True
            if seen:
                self.log(f"[{n}] 备战席{index}号 {seen[0]}:{'、'.join(seen[1])}")
            if result.forced is not None:
                self._forced = result.forced
                self.log(f"[{n}] 备战席{index}号 {seen[0]} 打开后关不掉,交给模型当场选")
                break
        self.ledger.items.update(result.seen)
        if not touched:
            return None
        frame = self._grab()
        return frame, self.ocr(frame.image)

    @measured("inspect")
    def _read_aha(self, n: int, frame, boxes: list[TextBox]) -> tuple | None:
        """激活了欢愉(左上有阿哈面板)时点开阿哈详情卡读装备格(阿哈身上有什么、哪格锁着、下一件阿哈装备和哪格合成),
        关掉后交给模型。阿哈的装备整局固定(维护者 2026-12-12),读一次就够:交给阿哈合成后执行层按确认框更新;
        道具拖到阿哈面板上、选了投资策略(aha_stale)、欢愉升到读卡以来没到过的档(开新格子)时再读;降档再升回来
        装备不变,不重读(棋盘识别偶尔少认一个人也不会反复点)。面板下的「有装备可合成」在面板合集满了时不显示,
        不靠它。动过画面返回最新的(画面, 文字),没动返回 None。"""
        if self.equipment_reader is None or self._node is None or self._aha_failed == self._node:
            return None
        tier = self._joy_tier()
        if self.prepare.aha is not None and not self.prepare.aha_stale:
            if tier is None or self._aha_tier is None or tier <= self._aha_tier:
                if tier is not None:
                    self._aha_tier = max(tier, self._aha_tier or 0)
                return None
        if aha_view.aha_panel(frame.image, bool(self.prepare.shop_now(boxes))) is None:
            return None
        ready = self.ready_prepare()                 # 收起商店:展开时点面板商店会自己收起,面板也换位置
        if ready is None:
            return None
        card = self.prepare.read_aha()
        if card is not None:
            self.prepare.aha, self.prepare.aha_stale = card, False
            self._aha_tier = max(tier, self._aha_tier or 0) if tier is not None else self._aha_tier
            self.log(f"[{n}] 阿哈的装备:{aha_view.describe(card, self.equipment)}")
        else:
            self._aha_failed = self._node
            self.log(f"[{n}] 阿哈详情卡没打开")
        frame = self._grab()
        return frame, self.ocr(frame.image)

    def _joy_tier(self) -> int | None:
        """上一次识别的场上欢愉凑到的档位(和羁绊那一行一样算);还没识别过棋盘时为 None。"""
        if not self._board:
            return None
        return situation.reached(self._board, self._role_facts(), aha_view.TRAIT, self.ledger.equipped)

    @measured("inspect")
    def _read_scripts(self, n: int, boxes: list[TextBox]) -> tuple | None:
        """星核猎手第一次出现在左侧羁绊列表时,点开羁绊详情读本局揭示的 3 件剧本装备(详情里只有图标,用装备模板认),
        关掉详情,名单记进整局事实。羁绊备注写着与它们同名的装备都是剧本装备,自己合成的同名装备角标是黄色、
        和发放的淡紫角标不同,所以装备栏按名单标(EquipmentReader.script_names)。整局最多试 2 次。
        动过画面返回最新的(画面, 文字),没动返回 None。"""
        reader = self.equipment_reader
        if reader is None or reader.script_names or self._script_tries >= 2 or bond_icon(boxes, "星核猎手") is None:
            return None
        self._script_tries += 1
        ready = self.ready_prepare()                 # 收起商店、画面静止:商店展开时详情会被盖住
        if ready is None:
            return None
        icon = bond_icon(ready[1], "星核猎手")
        if icon is None:
            return ready
        self.device.click(*icon)
        names: list[str | None] = []
        for _ in range(10):
            time.sleep(0.2)
            frame = self._grab()
            seen = self.ocr(frame.image)
            if find(seen, "^星核猎手$", region=SCRIPT_PANEL_TITLE) is not None and has(seen, "剧本装备"):
                time.sleep(0.3)                          # 图标有淡入
                names = reader.read_script_panel(self._grab().image)
                break
        self.device.click(*CLOSE_POINT)
        time.sleep(0.6)
        known = list(dict.fromkeys(x for x in names if x))
        if known:
            reader.script_names = set(known)
            missing = sum(1 for x in names if not x)
            self.ledger.add_fact(f"星核猎手本局揭示的剧本装备:{'、'.join(known)}"
                                 + (f"(还有 {missing} 件图标没认出)" if missing else "")
                                 + ";与它们同名的装备都是剧本装备(包括自己合成的),装备栏里标「星核猎手剧本装备」")
            self.log(f"[{n}] 星核猎手剧本装备:{'、'.join(x or '认不出' for x in names)}")
        else:
            self.log(f"[{n}] 星核猎手详情没打开或图标都没认出")
        frame = self._grab()
        return frame, self.ocr(frame.image)

    @measured("inspect")
    def _read_chimeras(self, n: int, boxes: list[TextBox]) -> tuple | None:
        """奇兽花园弹窗:没读过的带「详情」的奇美拉,逐个点「详情」读效果和连携效果(普通奇美拉没有连携效果),
        再关掉面板,交给模型时一起列出。原来模型要自己一张张点详情(2026-11-30 那局 1-1 为此问了 4 轮,还点错一次标号)。
        每个(节点, 名字)最多自动点一次,避免没打开时死循环;关不掉或界面变了就停下,读到多少给多少。
        动过画面返回最新的(画面, 文字),没动返回 None。"""
        if chimeras.detail_open(boxes):
            return None            # 模型自己打开了详情面板:不去动它
        options = chimeras.read_options(boxes)
        todo = [c for c in options if c.detail and c.name and c.name not in self._chimeras
                and (self._node, c.name) not in self._chimera_tried]
        if not todo:
            return None

        def glance() -> tuple:
            frame = self._grab()
            return frame, self.ocr(frame.image)

        def wait(done, tries: int = 10) -> tuple:
            for _ in range(tries):
                time.sleep(0.2)
                frame, seen = glance()
                if done(seen):
                    return frame, seen, True
            return frame, seen, False

        frame = None
        for c in todo:
            self._chimera_tried.add((self._node, c.name))
            self.device.click(*c.detail)
            frame, seen, opened = wait(chimeras.detail_open)
            if not opened:
                self.log(f"[{n}] 奇美拉「{c.name}」的详情没打开")
                if classify(seen) != "garden" or len(chimeras.read_options(seen)) < len(options):
                    break
                continue
            if find(seen, chimeras.LINK) is None:
                # 面板刚淡入时顶部「奇美拉」可能先出现,再看一眼确认是否有「连携效果」
                time.sleep(0.2)
                frame2, seen2 = glance()
                if chimeras.detail_open(seen2):
                    frame, seen = frame2, seen2
            detail = chimeras.read_detail(seen)
            if detail is not None:
                self._chimeras[c.name] = detail
                if detail[1]:
                    self.log(f"[{n}] 奇美拉「{c.name}」:{detail[0]} 连携效果:{detail[1]}")
                else:
                    self.log(f"[{n}] 奇美拉「{c.name}」:{detail[0]}(无连携效果)")
            self.device.click(*chimeras.DETAIL_CLOSE)
            frame, seen, closed = wait(lambda b: not chimeras.detail_open(b))
            if not closed or classify(seen) != "garden":
                self.log(f"[{n}] 奇美拉详情面板关闭后界面不对,停止读详情")
                break
        if frame is None:
            return None
        frame = self._grab()
        return frame, self.ocr(frame.image)

    def _lineup(self) -> str:
        if not self._board:
            return ""
        zones = {"front": "前台", "back": "后台"}
        return ";".join(f"{label} " + "、".join(s.name or "?" for s in self._board if s.zone == z and not s.empty)
                        for z, label in zones.items())

    # ---------------------------------------------------------------- 固定流程

    @measured("ready_prepare")
    def ready_prepare(self, *, boss: bool = False) -> tuple | None:
        """关键操作(收集节点、开晶矿、看道具)前确认界面状态(维护者建议):是备战界面、商店收起、棋盘中间没有弹窗、
        画面静止。奇遇伙伴常在开局等时候弹出动画(如「团队规模提升」),这时的点击、手柄操作都会被吞掉。
        首领备战还要等右侧按钮出现。等不到就返回 None。

        备战回合开头游戏会自动展开商店,而且是在棋盘中间的「备战阶段」横幅播完以后:横幅还在、或者横幅刚消失
        商店还没弹出来时都不算就绪,不然点下去时商店正好盖上来,点在商店的角色卡上就买下了(2026-12-21 那局 2-1,
        收集节点点顶部第一个节点,买下了商店第 1 格)。这个节点还没见过横幅和商店展开时,至少等 SHOP_AUTO_WAIT 秒
        (1-1 开局没有横幅,商店也不自动展开)。"""
        start = time.monotonic()
        deadline = start + READY_SECONDS
        node = self._node
        prev, popup = None, []
        banner_at: float | None = None      # 最近一次看到「备战阶段」横幅的时刻
        while time.monotonic() < deadline:
            frame = self._grab()
            boxes = self.ocr(frame.image)
            if classify(boxes) != "prepare":
                return None
            if read_panel(boxes) is not None:
                self.log("备战席道具的选择面板开着(要选完才能关),固定流程先跳过")
                return None
            if self.prepare.shop_now(boxes):
                self.prepare.set_shop(PrepareResult(), boxes, False)
                self._prep_settled = node       # 自动展开已经发生(或本来就开着):收起以后不会再自己弹
                prev = None
                continue
            if prep_banner(boxes):
                self._prep_settled = None       # 同一节点又播了横幅(从选择界面回来)也要重新等商店弹出
                banner_at = time.monotonic()
                deadline = max(deadline, banner_at + SHOP_AFTER_BANNER + 2.0)
                prev = None
                time.sleep(0.3)
                continue
            confirm = find_compose_confirm(frame.image)
            if confirm is not None:
                self.device.click(*cancel_point(confirm))
                time.sleep(0.8)
                prev = None
                continue
            banner = companion_banner(boxes)          # 奇遇伙伴的横幅盖在备战界面上:先点掉再继续
            if banner is not None:
                self.device.click(*banner)
                time.sleep(0.8)
                prev = None
                continue
            popup = overlay_texts(boxes)
            controls_ready = not boss or find(boxes, BOSS_PREP_BUTTON, region=BOSS_PREP_BUTTON_AREA) is not None
            now = time.monotonic()
            if banner_at is not None:
                shop_pending = now - banner_at < SHOP_AFTER_BANNER
            else:
                shop_pending = node is not None and self._prep_settled != node and now - start < SHOP_AUTO_WAIT
            if (controls_ready and not popup and not shop_pending and prev is not None
                    and frame_diff(prev, frame.image) < STABLE_DIFF):
                self._prep_settled = node
                return frame, boxes
            prev = frame.image
            time.sleep(0.3)      # 两眼之间还隔着一次整屏识别,静止的判断不会太短(原来 0.6 秒)
        self.log("界面一直没静下来" + (f"(棋盘上有:{'、'.join(popup[:4])})" if popup else "") + ",固定流程先跳过")
        return None

    def macros(self, image, boxes: list[TextBox], node: str | None) -> str | None:
        """备战回合开始先做的固定流程(先确保商店收起):新位面先收集节点序列,再开晶矿(M7A 的时机:
        每个备战回合一开始、买东西之前先开)。做了什么就返回说明(这一步不再问模型),什么都没做返回 None。"""
        if not node or read_panel(boxes) is not None:   # 道具面板开着(聘用书要当场选):先交给模型
            return None
        plane = node.split("-")[0]
        full = self._crystal_full is not None and self._crystal_full[0] == node   # 等模型腾出备战席,出战前再开
        pending_companion = plane == "1" and not self._companion_done   # 奇遇伙伴整局只读一次,第一位面读
        boss = "boss" in self.ledger.node_kinds.get(node, ()) or find(boxes, SPOTLIGHT_BUTTON) is not None
        pending_spotlight = boss and node not in self._spotlight_opened
        if (plane == self._surveyed and (full or self._crystal_fails.get(node, 0) >= CRYSTAL_TRIES)
                and not pending_companion and not pending_spotlight):
            return None   # 没有要做的
        ready = self.ready_prepare(boss=boss)
        if ready is None:
            if plane != self._surveyed and self._survey_waits.get(node, 0) < SURVEY_WAITS:
                # 新位面还没收集节点和词条:先别叫模型(Codex 2026-11-16 那局 1-1 开局弹窗没静下来,
                # 固定流程被跳过,模型在 1-1 决策时没有节点序列和词条,1-2 才补上)
                self._survey_waits[node] = self._survey_waits.get(node, 0) + 1
                time.sleep(1.5)
                return f"等界面静下来再收集本位面的节点(第 {self._survey_waits[node]} 次)"
            return None
        frame, boxes = ready
        if plane != self._surveyed:
            # 打不开位面详情(节点图标正在播动画时点击会被吞,2026-11-16 实机)就下个回合再试。
            # survey_plane 内部已经等了两轮、点了两次,所以这里给 2 次机会就够,别把一个位面拖太久
            tries = self._survey_tries[plane] = self._survey_tries.get(plane, 0) + 1
            if tries >= 2:
                self._surveyed = plane
            affixes: list[tuple[str, str]] = []
            lines = survey_plane(self.device, self.ocr, self.log, affixes=affixes, book=self.affixes,
                                 debug=self.trace.root / "debug")
            if lines is not None:
                self._surveyed = plane
            if lines:
                self.ledger.plane_nodes = f"位面 {plane}(从左到右):\n" + "\n".join(f"- {t}" for t in lines)
                self.ledger.node_kinds.update(node_types(lines))
                self.ledger.node_briefs.update(node_briefs(lines))
                self.ledger.add_fact(f"位面 {plane} 的节点(从左到右):" + " | ".join(compact_node(t) for t in lines))
                self.log(f"位面 {plane} 的节点:{' | '.join(lines)[:300]}")
            if affixes:
                self._plane_affixes[plane] = [name for name, _ in affixes]
                self._macro_detail["affixes"] = [{"name": n, "desc": d} for n, d in affixes]
                self._refresh_knowledge()
            if affixes and affixes != self._affixes:
                # 有的词条会左右全局方向(如「虚数熄火」不用虚数主 C、「能量逃逸」不用靠能量放大招的主 C,维护者举例)
                self._affixes = affixes
                text = ";".join(f"{n}({d})" if d else n for n, d in affixes)
                self.ledger.add_fact(f"位面 {plane} 的敌人词条:{text}")
                self.log(f"位面 {plane} 的敌人词条:{text[:300]}")
            return "收集本位面的节点序列"
        if pending_companion:
            # 第一位面收集完词条和节点,顺手点左上角读本局的奇遇伙伴(维护者 2026-11-16 指定的时机):
            # 详情页左下角列着本局所有伙伴,悬停读气泡。读不到下个节点再试一次,不影响备战。
            self._read_companions()
            return "读取本局奇遇伙伴"
        if not full:
            did = self._open_crystals(frame.image)
            if did is not None:
                return did
        if node not in self._spotlight_opened:
            button = find(boxes, SPOTLIGHT_BUTTON)
            if button is not None:
                self.device.click(float(button.x), float(button.y))
                self._spotlight_opened.add(node)
                time.sleep(1.0)
                return "打开主角光环选择(首领节点要选完光环才能出战)"
        return None

    def _note_roster(self, seen: dict[str, bool]) -> None:
        """记下这局见到的角色是试用还是自己的(商店、补给卡面上的「试用」标签)。一次标过试用就算试用。"""
        for name, trial in seen.items():
            if name and (trial or name not in self._trial):
                self._trial[name] = trial or self._trial.get(name, False)

    @measured("knowledge")
    def _refresh_knowledge(self) -> None:
        """对局中读到的伙伴、词条刷进知识库(网页知识库马上能看到);失败不影响对局。"""
        try:
            from ..knowledge.sync import refresh_local

            refresh_local()
        except Exception as e:  # noqa: BLE001
            self.log(f"刷新知识库里的伙伴、词条出错:{type(e).__name__}: {e}")

    @measured("inspect")
    def _read_companions(self) -> None:
        """点左上角读本局的奇遇伙伴(详情页左下角),记进本局经历。整局一次。"""
        if self._companion_done or self._companion_tries >= 2:
            return
        self._companion_tries += 1
        try:
            lines = read_companions(self.device, self.ocr, self.log, debug=self.trace.root / "debug")
        except UserInterrupt:
            raise
        except Exception as e:  # noqa: BLE001 - 读伙伴出错不耽误备战
            self.log(f"读奇遇伙伴出错:{type(e).__name__}: {e}")
            lines = None
        if lines is None:
            self._companion_done = self._companion_tries >= 2   # 试两次还读不到就放过
            return
        self._companion_done = True
        if lines:
            text = " / ".join(lines)[:500]
            # 标签不写「开局」:这条是第一位面收集完怪物词条和节点之后点左上角读到的,是正式的记录;
            # 开局界面上那条只有名字(见 reflex 的 run_intro)
            self.ledger.add_fact(f"本局奇遇伙伴(详情页读到):{text}")
            self.log(f"本局奇遇伙伴:{text[:300]}")
            known = {self.ledger.companion} | {c.get("name", "") for c in _companion_book()}
            found = []
            for line in lines:      # 名字和效果一起交给档案(本机 companions.local.yaml)
                name, desc = companion_of_bubble(line, known)
                found.append({"name": name or "(没认出名字)", "text": line})
                if name and self.on_companion:
                    self.on_companion(name, desc)
            self._macro_detail["companions"] = found
            self._companions = [c["name"] for c in found]
            self._refresh_knowledge()

    @measured("crystals")
    def _open_crystals(self, image, *, requested: bool = False) -> str | None:
        """开晶矿,返回结果说明;没有晶矿返回 None。自动开启每个节点有失败次数上限,模型主动要求(requested)时不受限。"""
        node = self._node or ""
        if not requested and self._crystal_fails.get(node, 0) >= CRYSTAL_TRIES:
            return None
        result = open_crystals(self.device, image, self.log, ocr=self.ocr, debug=self.trace.root / "debug")
        if result is None:
            self._crystal_full = None
            return None
        if result.opened:
            self._crystal_fails.pop(node, None)
        elif not result.full:
            self._crystal_fails[node] = self._crystal_fails.get(node, 0) + 1
        self._crystal_full = (node, result.after) if result.full else None
        return result.text()

    def _open_crystals_on_request(self) -> str:
        ready = self.ready_prepare()
        if ready is None:
            return "开启晶矿需等待备战界面就绪"
        return self._open_crystals(ready[0].image, requested=True) or "未识别到可开启的晶矿"

    def _crystals_before_ready(self) -> str | None:
        """点出战前(商店已收起)再看一次晶矿:回合中途拿到的、开头因为备战席满了没开成的。
        开到了东西就先不出战,让模型看看新局面;每个节点只拦一次,免得来回卡住。"""
        node = self._node
        if not node or self._ready_checked == node:
            return None
        self._ready_checked = node
        try:
            if not find_orbs(self._grab().image):
                self._crystal_full = None
                return None
            ready = self.ready_prepare()
            did = self._open_crystals(ready[0].image) if ready else None
        except UserInterrupt:
            raise
        except Exception as e:  # noqa: BLE001 - 开晶矿出错不耽误出战
            self.log(f"出战前开晶矿出错:{type(e).__name__}: {e}")
            return None
        if did is None or did.startswith("尝试"):
            return None
        return f"出战前{did}(先没出战,看看拿到了什么;没有要做的就再 ready)"

    def reflex(self, screen: str, image, boxes: list[TextBox], record: dict, sig: set[str]) -> list[Action] | None:
        """不需要模型的界面:返回要做的操作;需要模型判断时返回 None。"""
        if screen != "settlement":
            self._settlement_tries = 0
        if screen != "battle_end":
            self._end_waits = 0
        if screen != "previous_run":
            self._result_page, self._result_tries = None, 0
        if screen != "quit_dialog":
            self._quits = 0
        match screen:
            case "tap_continue":
                # 提示文字的位置随界面变:奇遇伙伴的横幅提示在 y≈0.655,原来固定的 0.62 点不到,横幅一直挂着,
                # 后面的固定流程就被跳过了(2026-11-16 实机)。按 M7A 的做法点这段文字本身。
                point = companion_banner(boxes)
                if point is not None:
                    return [Action(type="click", x=point[0], y=point[1], reason="跳过奇遇伙伴的介绍横幅")]
                hint = find(boxes, "点击空白处继续")
                if hint is not None:
                    return [Action(type="click", x=float(hint.x), y=float(hint.y), reason="点击空白处继续")]
                return [Action(type="click", x=0.5, y=0.62, reason="点击空白处继续")]
            case "battle_end":
                self._note_outcome(boxes, record)
                # 提示文字没读出来(淡入淡出中)时先等一等,按钮出来就是节点结算页;等够了再按原来的位置点
                if find(boxes, BATTLE_END_HINT) is None and self._end_waits < END_WAITS:
                    self._end_waits += 1
                    return [Action(type="wait", seconds=1.0, reason="战斗结算页还在过渡")]
                return [Action(type="click", x=0.5, y=0.83, reason="点击空白加速")]
            case "run_intro":
                name = companion_name(boxes)
                if name and not self.ledger.companion:
                    self.ledger.companion = name
                    self.ledger.add_fact(f"奇遇伙伴 {name}(开局界面,效果见之后读到的那条)")
                    if self.on_companion:
                        self.on_companion(name, "")          # 开局界面只有名字,效果等第一位面读完再补
                        self._refresh_knowledge()
                intro = intro_text(boxes)[:600]
                if intro and intro != self.ledger.intro:
                    self.ledger.intro = intro
                bosses = intro_bosses(boxes)
                if bosses:
                    self.ledger.add_fact(f"本局首领:{bosses}", replace_prefix="本局首领:")
                return [Action(type="click_text", text="下一步", reason="开局介绍")]
            case "home":
                return [Action(type="click_text", text="开始「货币战争」")]
            case "difficulty":
                # 程序选最多试 2 次;再不行交给模型,模型也调了 DIFFICULTY_LLM_STEPS 步还没开局就暂停请人处理
                if self._difficulty_tries < 2:
                    self._difficulty_tries += 1
                    actual = difficulty_select.select(self.device, self.ocr, self.difficulty, self.log)
                    if actual:
                        # 记实际开局的难度(目标是「最高职级」或还没解锁时和设置的不一样),设置的另记一项
                        self._difficulty_set = True
                        self.ledger.difficulty = actual
                        self.trace.meta(difficulty=actual,
                                        **({"difficulty_target": self.difficulty} if actual != self.difficulty else {}))
                        record["note"] = f"难度 {actual}"
                        return [Action(type="click_text", text="开始对局", reason=f"难度已调到 {actual}")]
                    self.log("难度没能自动选好" + (",再试一次" if self._difficulty_tries < 2 else ",交给模型"))
                    if self._difficulty_tries < 2:
                        return [Action(type="wait", seconds=0.5, reason="重试选难度")]
                self._difficulty_llm += 1
                if self._difficulty_llm > DIFFICULTY_LLM_STEPS:
                    return [Action(type="pause", reason=f"难度没能调到 {self.difficulty},请手动选好后点开始对局")]
                return None
            case "mode_select":
                return [Action(type="click_text", text="标准博弈"), Action(type="click_text", text="进入标准博弈")]
            case "mode_resume":
                if find(boxes, "^标准博弈$", region=(0.28, 0.10, 0.65, 0.12)) is None:
                    return [Action(type="pause", reason="已有对局的模式未确认为标准博弈,保留进度")]
                if self.resume:
                    return [Action(type="click_text", text="继续进度", reason="接回已保存的标准博弈")]
                # 不继续上一局:先放弃并结算(M7A _settle_saved_match),结算页按旧局清理翻过去,回到首页再按设置开新局
                self._abandons += 1
                if self._abandons > 3:
                    return [Action(type="pause", reason="放弃已有对局多次尝试仍未推进,保留当前页面")]
                end = find(boxes, ABANDON, region=ABANDON_BUTTON)
                x, y = (float(end.x), float(end.y)) if end is not None else ABANDON_POINT
                record["note"] = "设置为不继续上一局:放弃并结算"
                return [Action(type="click", x=x, y=y, reason="不继续上一局,放弃并结算后开新局")]
            case "abandon_confirm":
                self._abandons += 1
                if not self.resume and self._abandons <= 4:
                    ok = find(boxes, ABANDON, region=ABANDON_CONFIRM)
                    x, y = (float(ok.x), float(ok.y)) if ok is not None else ABANDON_CONFIRM_POINT
                    return [Action(type="click", x=x, y=y, reason="确认放弃并结算已有对局")]
                if self.resume:
                    return [Action(type="key", key="escape", reason="设置为继续上一局,关掉放弃对局的确认框")]
                return [Action(type="pause", reason="放弃已有对局的确认框多次尝试仍未推进,保留当前页面")]
            case "settlement":
                if self.in_run:
                    return self._end_run(boxes, record, leave=True)
                record["note"] = "处理启动前的旧局结算"
                self._settlement_tries += 1
                if self._settlement_tries > 4:
                    return [Action(type="pause", reason="旧局结算多次尝试仍未推进,保留当前页面")]
                if find(boxes, "对局评价|对局总结") and find(boxes, "^下一步$") is None:
                    return [Action(type="click", x=0.5, y=0.832, reason="离开启动前的旧局结算页")]
                return [Action(type="click_text", text="下一步", reason="离开结算界面")] if find(boxes, "^下一步$") else []
            case "node_result":
                self._note_outcome(boxes, record)
                self._read_hp_detail(boxes, record)
                self._read_damage(boxes, record)
                self._flush_battle()
                if find(boxes, "^前往结算$"):
                    return [Action(type="click_text", text="前往结算", reason="最后一场打完或小队生命耗尽,去整局结算")]
                if self._stop_at("battle", boss="boss" in self.ledger.node_kinds.get(self._node or "", set())):
                    record["note"] = self._stop.describe()   # 停在节点结算页,不点继续
                    return []
                return [Action(type="click_text", text="继续挑战", reason="节点结算")]
            case "deploy_confirm":
                # 出战时「可出战角色人数未达上限」(设计文档 7.3)。少不少人出战由模型决定,出战时由执行器按模型的
                # 决定答;这里单独看到这个框,多半是执行器点的没生效。原来「这个节点提示过」就自动确认:2026-11-24 那局
                # 2-1 执行器的取消没点上,这里接着点了确认,模型没看到提示就 6/7 出战了。现在只有执行器已经按模型的决定
                # 点过确认时才补点确认,其余一律取消、告诉模型。不勾「本局不再提示」——勾上后少上人游戏就不再提醒
                node = self._node or ""
                if self.prepare.short_ok == node:
                    ok = find(boxes, "^确认$")
                    self._ready_at = time.monotonic()      # 接下来是出战过场,不问模型
                    x, y = (float(ok.x), float(ok.y)) if ok is not None else UNDERSTAFFED_CONFIRM
                    return [Action(type="click", x=x, y=y, reason="模型看过人数未满的提示后仍决定出战")]
                self.prepare.understaffed[node] = self.prepare.deployed
                self._notice = "上次点出战时" + understaffed_note(self.prepare.deployed).removeprefix("没有出战:") + "。"
                cancel = find(boxes, "^取消$")
                x, y = (float(cancel.x), float(cancel.y)) if cancel is not None else UNDERSTAFFED_CANCEL
                return [Action(type="click", x=x, y=y, reason="人数未满,先交回模型")]
            case "previous_run":
                if self.in_run:
                    # 从整局结算页点过来的,或者没认出结算页、直接到了阵容总结或伤害统计:对局在这一页结束
                    return self._end_run(boxes, record)
                page = result_page(boxes)
                self._result_tries = self._result_tries + 1 if page == self._result_page else 1
                self._result_page = page
                record["note"] = "对局伤害统计" if page == "statistics" else "对局阵容总结"
                if self._result_tries > 4:
                    return [Action(type="pause", reason="结算后续页面多次尝试仍未推进,保留当前页面")]
                button = "返回货币战争" if page == "statistics" else "下一页"
                if find(boxes, f"^{button}$"):
                    return [Action(type="click_text", text=button, reason=record["note"])]
                if page is not None:
                    return [Action(type="click", x=0.5, y=0.832, reason=f"{record['note']}的{button}按钮漏读,按实测位置点击")]
                return [Action(type="pause", reason="无法确认结算后续页面,保留当前页面")]
            case "quit_dialog":
                # 误按 Esc 弹出的中断确认:两个按钮都会离开对局,再按一次 Esc 关掉(2026-11-14 记录里这样关掉过)
                self._quits += 1
                if self._quits > 3:
                    return [Action(type="pause", reason="中断确认框关不掉,请人处理")]
                return [Action(type="key", key="escape", reason="关掉中断确认框")]
            case "reconnect":
                ok = find(boxes, "^确认$")
                if ok is not None and lit(image, ok):
                    return [Action(type="click_text", text="确认", reason="断线后重新连接")]
                return [Action(type="wait", seconds=2, reason="等重连提示的确认按钮")]
            case "disconnected":
                return [Action(type="pause", reason="游戏连接中断,请人处理")]
            case "tap_close":
                b = find(boxes, "点击空白处关闭")
                return [Action(type="click", x=float(b.x), y=float(b.y), reason="点击空白处关闭")]
            case "reward_limit" | "empty_front":
                # 助燃券到上限的提示只能确认;「前台区域无角色」确认后回到棋盘重新部署(M7A)
                return [Action(type="click_text", text="确认", reason=SCREEN_NAMES.get(screen, screen))]
            case "spotlight_info":
                # 有亮着的「重选主角」按钮(或重选引导)时交给模型决定是否重选;没有可用重选按钮时自动点右上角 X 关闭
                reselect = [b for b in boxes if "重选主角" in b.text]
                if find(boxes, "前往重选") is None and not any(image is None or lit(image, b) for b in reselect):
                    x, y = SPOTLIGHT_INFO_CLOSE
                    return [Action(type="click", x=x, y=y, reason="关掉主角光环与奇遇详情")]
            case "rail_shop":
                node = self._node or ""
                self._rail[node] = self._rail.get(node, 0) + 1
                if self._rail[node] > RAIL_STEPS:
                    x, y = CLOSE_CORNER
                    return [Action(type="click", x=x, y=y, reason="开拓商店停留太久,关掉")]
                launch = find(boxes, "星穹列车")
                if launch is not None and node not in self._rail_launched:
                    # 星穹列车的价格是 0 时免费启动,启动后才有商品目录(M7A)
                    price = re.sub(r"\D", "", read_crop(image, self.ocr, (0.580, 0.330, 0.025, 0.045)))
                    if price == "0":
                        self._rail_launched.add(node)
                        return [Action(type="click", x=float(launch.x), y=float(launch.y),
                                       reason="免费启动星穹列车")]
            case "prepare":
                if self._ready_at and time.monotonic() - self._ready_at < READY_SECONDS:
                    return [Action(type="wait", seconds=1.5, reason="等待出战过场结束")]
                # 残留的合成确认框会挡住所有操作(实机:确认没点下去,之后开商店、装备、出战全都无效)
                confirm = find_compose_confirm(image)
                if confirm is not None:
                    x, y = cancel_point(confirm)
                    return [Action(type="click", x=x, y=y, reason="清掉残留的合成确认框")]
                # 进入备战时屏幕中央会播「备战阶段」横幅,动画期间点击无效
                if find(boxes, "^备战阶段$", region=PREP_BANNER_REGION):
                    return [Action(type="wait", seconds=1.5, reason="备战阶段开场动画")]
            case "other":
                if find(boxes, TRANSIENT):
                    return [Action(type="wait", seconds=1.5, reason="自动消失的过场")]
                if time.monotonic() - self._ready_at < POST_READY and not find(boxes, CLICKABLE):
                    return [Action(type="wait", seconds=1.5, reason="出战后的过场")]
                entry_actions = self.entry.plan(screen, image, boxes, in_run=self.in_run)
                if entry_actions is not None:
                    record["entry"] = {"page": self.entry.page}
                    return entry_actions
                if len(meaningful(boxes)) < 2:
                    return [Action(type="wait", seconds=1.5, reason="过场或加载中")]
                ep = self.episode
                if ep is not None and ep.waiting and similar(sig, self._last_sig) > 0.6 and self._waits < 10:
                    self._waits += 1
                    return [Action(type="wait", seconds=3, reason="画面与上一步相似,继续等待")]
        return None

    # ---------------------------------------------------------------- 回合

    def _key(self, screen: str, sig: set[str]) -> tuple:
        ep = self.episode
        if screen == "privilege_choice":
            return ("prepare", self._node)
        if screen == "other":
            # 模型操作后弹出的界面(角色详情、确认框……)仍属于原来的回合
            return ep.key if ep is not None and ep.pending else ("other", frozenset(sig))
        return (screen, self._node)

    def close_episode(self, *, interrupted_by: str | None = None) -> None:
        ep, self.episode = self.episode, None
        prev_results = list(self._results)
        self._results = []
        if ep is None:
            return
        interrupted = bool(interrupted_by and ep.screen == "prepare" and interrupted_by not in CLOSES)
        if interrupted and prev_results:
            label = SCREEN_NAMES.get(interrupted_by or "", interrupted_by or "新面板")
            self._handoff = (f"## 上一批操作交接(备战被「{label}」打断)\n"
                             + "\n".join(f"- {r}" for r in prev_results)
                             + "\n(旧操作和旧标号不再自动继续;请按当前界面重新判断。)")
        choice = ""    # 选择界面最后选中的(能确定时,经历里只写这个)
        if ep.screen == "environment_choice":
            picked = ep.chosen.get("portals") or self._picked(ep.done, "portals")
            if picked:
                choice = f"选了「{picked[0]}」"
                self.ledger.environment = picked[0]
                self.ledger.add_fact(f"投资环境 {picked[0]}:{picked[1]}")
            elif self.guides is not None:
                envs = sorted(self.guides.environments, key=len, reverse=True)
                for d in reversed(ep.done):
                    env = next((e for e in envs if e in d), None)
                    if env:
                        self.ledger.environment = env
                        break
        if ep.screen == "strategy_choice":
            picked = ep.chosen.get("augments") or self._picked(ep.done, "augments")
            if picked:
                choice = f"选了「{picked[0]}」"
                self.ledger.strategies.append(picked[0])
                self.ledger.picks.append({"kind": "strategies", "name": picked[0], "node": ep.node})
                self.prepare.aha_stale = True     # 投资策略可能改阿哈的装备:下个备战阶段重读详情卡
                self.ledger.add_fact(f"投资策略 {picked[0]}({ep.node or '开局'} 拿到):{picked[1]}")
        if ep.screen == "spotlight_choice":
            picked = ep.chosen.get("spotlights") or self._picked(ep.done, "spotlights")
            if picked:
                if picked[0] == "从师":
                    self._mentor_until = time.monotonic() + 18
                role = f" → {ep.spotlight_role}" if ep.spotlight_role else "(角色未识别)"
                choice = f"选了「{picked[0]}」{role}"
                self.ledger.spotlights.append(picked[0])
                self.ledger.picks.append({"kind": "spotlights", "name": picked[0], "node": ep.node,
                                          "role": ep.spotlight_role or None})
                self.ledger.add_fact(f"主角光环 {picked[0]}{role}({ep.node or '节点未知'} 选择):{picked[1]}")
        if ep.screen == "mentor":
            self._mentor_until = 0.0
        if ep.screen == "hack" and any("确认更换" in d for d in ep.done):
            # 改选骇入效果:银狼身上原来的骇客改件被换下,新的进装备栏,要重新穿(2026-11-19 那局 1-8、3-2 实机)
            for role in list(self.ledger.equipped):
                self.ledger.unequip(role, item=HACK_MOD)
        if ep.screen == "difficulty":
            return
        # 本局经历里留一行:进场数字、阵容(备战)或选中的(选择界面) + 模型自己写的回合小结(没写就用它最后的判断开头)。
        # 小结已经说了做了什么、为什么,有小结的备战回合不再附操作流水(2026-12-06 瘦身,输入降噪研究第 5 条;
        # 3-4 时经历 1.1 万字,一半是备战行的流水,带着坐标和「以截图为准」这类程序提示);完整流水在 steps.jsonl
        # 备战被盖层面板打断时,模型在执行前写的 summary 是对未完成动作的预测,不作为最终结果写入本局经历
        if ep.summary and not interrupted:
            tail = f"小结:{ep.summary}"
        elif ep.analysis and not interrupted:
            tail = f"判断:{ep.analysis[:150]}" + ("…" if len(ep.analysis) > 150 else "")
        elif interrupted:
            tail = "(备战被面板打断)"
        else:
            tail = ""
        ops = "" if (ep.summary and not interrupted) and ep.screen == "prepare" else brief_ops(ep.done)
        # 一条最长 MAX_LINE 字,超出时只截操作的前段,小结和阵容留全(原来整条截到 600 字,末尾的小结整个丢掉,Codex 2026-11-16)
        if ep.screen == "prepare" and ep.node:
            rec = self.ledger.node(ep.node)
            lineup = (rec.lineup or self._lineup())[:200]
            parts = [f"进场 {rec.start}"] if rec.start and not rec.logged else []
            rest = [f"阵容:{lineup}"] if lineup else []
            head = f"[{ep.node} 备战] "
            room = max(60, MAX_LINE - len(head) - len(";".join(parts + rest)) - len(tail) - 10)
            if ops or not ep.summary:
                parts.append(f"操作:{_tail(ops, room)}" if ops else "没有操作")
            rec.logged, rec.lineup = True, ""
            self.ledger.add(head + ";".join(parts + rest) + (f" | {tail}" if tail else ""))
        elif ep.done or tail:
            name = SCREEN_NAMES.get(ep.screen, "其他界面")
            head = f"[{ep.node or '开局'} {name}] "
            room = max(60, MAX_LINE - len(head) - len(tail) - 4)
            body = choice or _tail(ops, room)
            self.ledger.add(head + " | ".join(p for p in (body, tail) if p) if body or tail else head + "没有操作")

    def _picked(self, done: list[str], kind: str) -> tuple[str, str] | None:
        """选择界面最后点中的条目(按「点击「名字」」的文字查知识库):(名字, 官方描述)。点的是坐标就认不出,返回 None。
        投资策略的卡面标题有时只有前半截(「爆晶矿」对「爆晶矿•金」),按前缀也算。"""
        index = getattr(self.brain, "index", None)
        by_name = getattr(index, "by_name", None)
        if not by_name:
            return None
        for d in reversed(done):
            m = re.search(r"点击「(.+?)」", d)
            if not m or m.group(1) in ("确认", "确定", "选择", "刷新", "确认选择", "确认更换"):
                continue
            text = m.group(1)
            for name in [text] + sorted((n for n in by_name if n.startswith(text) or (len(n) >= 2 and n in text)),
                                        key=len, reverse=True):
                hit = next((e for e in by_name.get(name, []) if e.kind == kind), None)
                if hit is not None:
                    return hit.name, hit.text
        return None

    def _role_tiers(self, screen: str, names: list[str] | None) -> tuple[dict[str, str], set[str] | None]:
        """按界面与站位确定角色条目分级(4.3):
        - 商店卡、补给、所挂攻略最终阵容里的角色 → full(两面数值);
        - 场上前台角色 → front;场上后台角色 → back;
        - 备战席其余角色 → brief(一句)。"""
        if screen != "prepare":
            return {}, None
        levels: dict[str, str] = {}
        field_roles: set[str] = set()
        for s in self._board or []:
            if not s.name or s.name.startswith("道具"):
                continue
            if s.zone == "front":
                levels[s.name] = "front"
                field_roles.add(s.name)
            elif s.zone == "back":
                if levels.get(s.name) != "front":
                    levels[s.name] = "back"
                field_roles.add(s.name)
            elif s.zone == "bench" and s.name not in levels:
                levels[s.name] = "brief"
        # 商店卡和所挂攻略最终阵容里的角色发 full 数值版(优先级高于 front/back/brief)
        for n in self._shop_names:
            if n:
                levels[n] = "full"
        for n in (self._guide.final_names if self._guide is not None else ()):
            if n:
                levels[n] = "full"
        return levels, field_roles

    @measured("hints")
    def _hints(self, screen: str, frame, boxes: list[TextBox], record: dict, opening: bool) -> tuple[str, list[str]]:
        hints, names = "", []
        if screen == "prepare":
            hints = ""   # 备战界面的操作说明已经在系统提示词里(整局不变、可缓存),不再每回合开场重发
            if self._notice:
                hints += "\n- " + self._notice
                self._notice = ""
            if find(boxes, "^幕后茶歇$", region=(0.85, 0.64, 0.15, 0.1)):
                hints += "\n- 这个节点是「幕后茶歇」:右侧按钮是「幕后茶歇」而不是「出战」,ready 会进入茶歇。"
            # 出战按钮那个位置会换字(M7A v2026.11.18):ready 点的是同一个位置
            if find(boxes, "^开启宝库$", region=(0.80, 0.60, 0.20, 0.15)):
                hints += "\n- 右侧按钮是「开启宝库」而不是「出战」:这是宝库节点,ready 会开启宝库。"
            skip = find(boxes, r"^跳过\s*[(（]\d+/\d+[)）]$", region=(0.80, 0.60, 0.20, 0.15))
            if skip:
                hints += f"\n- 右侧按钮是「{skip.text}」而不是「出战」:ready 会用掉一次跳过、直接跳过这场战斗。"
            full = self._crystal_full
            if full and full[0] == self._node:
                hints += (f"\n- 晶矿还剩 {full[1]} 个没开:备战席满了,晶矿里的角色放不下。出售或上场角色腾出备战席后,"
                          "可以用 open_crystals 再开;出战前程序也会再开一次。")
            if find(boxes, BENCH_FULL):
                hints += ("\n- 界面提示「备战席已满」:多出来的角色暂放在「出战」按钮左边,这时点出战不会开始战斗。"
                          "先出售角色或把角色上场腾出备战席,暂放的角色会自己进备战席。")
            if find(boxes, SPOTLIGHT_BUTTON):
                hints += ("\n- 右下角有「选择主角」:这个首领节点的主角光环还没选,选完才能出战。"
                          "要选时 click_text「选择主角」进入(会先收起商店)。")
            if find(boxes, "前置流程未结束"):
                hints += "\n- 界面提示「前置流程未结束」:可能还有没做完的流程(例如幕后茶歇里的选择),先回去做完。"
            unfold = find(boxes, "^展开$", region=COLLAPSED_POPUP)
            if unfold is not None:
                hints += (f"\n- 左上有「展开」({unfold.x:.3f},{unfold.y:.3f}):有收起的待选择弹窗(如奇兽花园选择奇美拉),"
                          "点它重新打开。")
            shop_entry = trait_shop(boxes)
            if shop_entry:
                hints += f"\n- {shop_entry}。"
            if find(boxes, "无法上阵同名角色|同名角色无法上阵"):
                hints += "\n- 界面提示「无法上阵同名角色」:场上已经有一个同名角色,刚才那次上场没成功。"
            if find(boxes, "剩余时间", region=(0.1, 0.0, 0.2, 0.12)):
                hints += "\n- 这是限时商店(左上角是剩余时间而不是「备战阶段」):时间到了自动关闭,期间可以买;不能出战。"
            try:
                self.prepare.bag_seen = None      # 这一轮没读到装备栏就不核对编号
                seen, record["state"], names = self.perceive(frame.image, boxes, self._node)
                hints += "\n\n## 程序识别的局面\n" + seen
            except Exception as e:  # noqa: BLE001 - 识别出错不影响模型照常决策
                self.log(f"[{record['step']}] 局面识别出错:{type(e).__name__}: {e}")
        elif opening and screen == "difficulty":
            hints = DIFFICULTY_HINT.format(target=self.difficulty)
        elif opening and screen == "spotlight_choice":
            hints = SPOTLIGHT_LAYOUT
        if screen in ("spotlight_choice", "spotlight_replace") and self._board:
            names = [s.name for s in self._board if s.zone in ("front", "back") and s.name]
        elif opening and screen == "environment_choice":
            hints = investment_hint(boxes, "environment_choice", self._env_left)
        elif screen == "tea_break":
            hints = TEA_BREAK_HINT
        elif screen in OVERLAY_HINTS:
            hints = OVERLAY_HINTS[screen]
        if screen == "garden":
            listed = chimeras.describe(chimeras.read_options(boxes), self._chimeras,
                                       refresh=chimeras.refresh_button(boxes))
            if listed:
                hints = (hints + "\n\n" + listed).strip()
        if screen == "supply":
            try:
                packs = read_supply(frame.image, boxes)
                self._note_roster({p.role: p.trial for p in packs if p.role})
                text = describe_supply(packs, supply_required(boxes))
                if text:
                    hints = (hints + "\n\n" + text).strip()
                    record.setdefault("state", {})["supply"] = [
                        {"index": p.index, "role": p.role, "traits": p.traits, "trial": p.trial, "equipment": p.equipment}
                        for p in packs]
                    names = [p.role for p in packs if p.role] + [e for p in packs for e in p.equipment]
            except Exception as e:  # noqa: BLE001 - 认不出就照旧只给标号
                self.log(f"[{record['step']}] 补给识别出错:{type(e).__name__}: {e}")
        if screen == "strategy_choice":
            left = investment_hint(boxes, "strategy_choice")
            if left:
                hints = (hints + "\n\n" + left).strip()
        if opening and screen in CHOICE_SCREENS and screen != "environment_choice" and (
                self._last_hud is not None or self._latest_hp is not None or self._latest_gold is not None):
            # 选择界面上看不到金币、生命和阵容:用最新有来源的读数并注明来源,不把旧血量当现状
            last = f"\n\n## 最近确认的局面数字(非本界面实时读数)\n{self._choice_vitals_text(boxes)}"
            if self.insurance_text():
                last += f",{self.insurance_text()}"
            if self._lineup():
                last += f"\n阵容:{self._lineup()}"
            after = self._after_text()
            if after:
                last += f"\n{after}"
            hints = (hints + last).strip()
        if screen in CHOICE_SCREENS:
            grey = [b.text for b in boxes if b.text in CONFIRM_TEXTS and not lit(frame.image, b)]
            if grey:
                hints += "\n" + GREY_CONFIRM.format(text=grey[0])
        if self._same >= 3:
            # 只陈述程序看到的事实,不替模型下结论(设计文档 6.3)
            hints += f"\n\n(程序观察:最近 {self._same} 步都在这个界面,画面几乎没变,前面的操作可能没有生效。)"
        return hints.strip(), names

    def _bounce_or_return(self, n: int, record: dict, screen: str, boxes: list[TextBox], sig: set[str]) -> str:
        """预处理期间界面切换提前返回时的兜底:连续多次未能进入模型决策就暂停,避免死循环绕过 STUCK_PAUSE。"""
        self._bounces += 1
        if self._bounces >= BOUNCE_PAUSE:
            count, self._bounces = self._bounces, 0
            self.log(f"[{n}] 预处理期间界面连续切换 {count} 步未能进入决策,暂停")
            return self.finish(record, screen, [Action(type="pause", reason="预处理期间界面反复切换,未能进入决策")],
                               boxes, sig)
        self._last_sig = sig
        self.trace.write(record)
        return screen

    def decide(self, n: int, frame, boxes: list[TextBox], screen: str, record: dict, sig: set[str]) -> str:
        if self._paused():       # 识别画面时点了暂停:先不问模型,继续后重新看画面
            self._hold()
            record["actions"] = ["对局暂停过,重新看画面"]
            self.trace.write(record)
            return screen
        self._flush_battle()     # 结算页没认出来时,问模型之前也要把上一场写进经历
        key = self._key(screen, sig)
        if self.episode is not None and self.episode.key != key:
            self.close_episode(interrupted_by=screen)
        ep = self.episode
        if ep is not None and ep.turns >= ep.max_turns:
            if ep.screen == "prepare" and screen == "prepare":
                if read_panel(boxes) is not None:
                    # 备战席道具选择面板开着时「出战」会被挡住, 先结束本回合让下一回合处理面板(受 STUCK_PAUSE 保护)
                    self.log(f"[{n}] 本备战阶段决策次数用完但道具选择面板开着,重置回合处理面板")
                    self.close_episode()
                    ep = None
                else:
                    self.log(f"[{n}] 本备战阶段的决策次数用完,直接出战")
                    return self._finish_prepare(record, [Action(type="ready", reason="决策次数用完")], boxes, sig, screen)
            else:
                self.close_episode()
                ep = None

        if screen == "prepare" and shop_state(boxes) and not prep_banner(boxes):
            self._prep_settled = self._node      # 商店已经展开过,这个节点不用再等它自动展开
        if ep is None and screen == "prepare":
            try:
                did = self.macros(frame.image, boxes, self._node)
            except UserInterrupt:
                raise
            except Exception as e:  # noqa: BLE001 - 固定流程出错就交给模型
                did = None
                self.log(f"[{n}] 固定流程出错:{type(e).__name__}: {e}")
            if did:
                if shop_state(boxes) is False:
                    self._on_shop_closed(frame.image, boxes)
                record["actions"] = [did]
                record.update(self._macro_detail)     # 读到的词条、伙伴,网页这一步显示详情
                self._macro_detail = {}
                if did.startswith("收集") and self.ledger.plane_nodes:
                    record["plane_nodes"] = self.ledger.plane_nodes
                self._last_sig = sig
                self.trace.write(record)
                return screen
            # 要商店收着才能做的事先做完:看新道具、点开认不出的卡。原来在开商店之后做,里面的 ready_prepare
            # 又把商店收了,模型拿到的是收着商店的画面,第一轮只能先点「商店」(2026-11-18 那局 9 次)
            fresh = self._peek_items(n, boxes)
            if fresh is not None:
                frame, boxes = fresh
            fresh = self._identify_unknown(n, frame, boxes)
            if fresh is not None:
                frame, boxes = fresh
            fresh = self._read_scripts(n, boxes)
            if fresh is not None:
                frame, boxes = fresh
            fresh = self._read_aha(n, frame, boxes)
            if fresh is not None:
                frame, boxes = fresh
            # 固定流程做完了(或这轮没有固定流程),再把角色商店打开给模型看。
            # 原来是在每轮开头就打开、紧接着固定流程又要求收起来,一开一收来回点,画面一直在闪
            # (维护者 2026-11-16 看到的「一直点商店」);现在只有真的要做固定流程时才收一次。
            if not self.prepare.shop_now(boxes) and read_panel(boxes) is None:
                frame = self._grab()
                boxes = self.ocr(frame.image)
                now = self.screen_of(frame.image, boxes)
                attempted = now == "prepare" and shop_state(boxes) is False
                if attempted:
                    self._on_shop_closed(frame.image, boxes, shrink=False)
                    boxes = self.prepare.set_shop(PrepareResult(), boxes, True)
                    frame = self.prepare.frame or frame
                    if not self.prepare.shop:
                        self.log(f"[{n}] 没能打开商店")
                    now = self.screen_of(frame.image, boxes)
                record["shot"] = self.trace.shot(n, frame.image)
                record["texts"] = [str(b) for b in boxes]
                node = self._node or ""
                if (attempted and now == "prepare" and not self.prepare.shop and self._shop_waits.get(node, 0) < SHOP_WAITS
                        and (find(boxes, "^备战阶段$", region=PREP_BANNER_REGION) or find(boxes, NOT_NOW))):
                    # 开场动画(横幅、金币、合成)没放完时商店点不开,游戏提示「该状态下不可使用」;原来照样交给模型,
                    # 模型只能 recheck(2026-11-19 那局 1-4、1-9、2-6、2-7、3-2 的第一轮)。等一下,下一步重来
                    self._shop_waits[node] = self._shop_waits.get(node, 0) + 1
                    record["actions"] = [f"开场动画还没放完,商店打不开,等一下再开(第 {self._shop_waits[node]} 次)"]
                    self._last_sig = sig
                    self.trace.write(record)
                    time.sleep(1.5)
                    return screen
                if now != "prepare":
                    record["screen"] = now
                    self._last_screen = now
                    sig = text_signature(boxes)
                    if attempted:
                        record["actions"] = [f"尝试打开商店后进入{SCREEN_NAMES.get(now, now)}"]
                    if now == "battle":
                        self._ready_at = 0.0
                        self._bounces = 0
                        return self.watch_battle(n, record, sig)
                    return self._bounce_or_return(n, record, now, boxes, sig)
        opening = ep is None
        opens = 0
        if opening and screen == "prepare" and self._node:
            opens = self._opens[self._node] = self._opens.get(self._node, 0) + 1
            if opens >= STUCK_PAUSE:
                self.log(f"[{n}] 节点 {self._node} 已经开了 {opens} 个备战回合还没推进,暂停")
                return self.finish(record, screen, [Action(type="pause", reason=f"节点 {self._node} 反复卡住")],
                                   boxes, sig)
        if screen == "garden":
            fresh = self._read_chimeras(n, boxes)
            if fresh is not None:
                frame, boxes = fresh
                record["shot"] = self.trace.shot(n, frame.image)
                record["texts"] = [str(b) for b in boxes]
                after = self.screen_of(frame.image, boxes)
                if after != "garden":
                    record["screen"] = after
                    self._last_screen = after
                    sig = text_signature(boxes)
                    record["actions"] = [f"读奇美拉详情后进入{SCREEN_NAMES.get(after, after)}"]
                    return self._bounce_or_return(n, record, after, boxes, sig)
        if screen == "prepare":
            fresh = self._await_camera(n, frame, boxes)
            if fresh is not None:
                frame, boxes = fresh
                record["shot"] = self.trace.shot(n, frame.image)
                record["texts"] = [str(b) for b in boxes]
        self._bounces = 0
        hints, names = self._hints(screen, frame, boxes, record, opening)
        if opening and self._handoff:
            hints = (self._handoff + "\n\n" + hints).strip() if hints else self._handoff
            self._handoff = ""
        if opens >= STUCK_WARN:
            hints += (f"\n\n(程序观察:这是节点 {self._node} 第 {opens} 次进入备战回合,前面的回合没有进入战斗;"
                      f"第 {STUCK_PAUSE} 次会暂停请人处理。)")
        if opening:
            ep = Episode(id=next(self._ids), key=key, screen=screen, node=self._node, role=role_of(screen),
                         max_turns=self.prepare_turns + 1 if screen == "prepare" else OTHER_TURNS)   # 多一轮留给单独的出战
            self.episode = ep
            self._set_vision(ep, n, screen, frame.image, boxes, record)
            ep.cache_at = self.ledger.stable_len()    # 本局经历在第一条消息的最前面,只往后加
            # 传档案本身:当前相关的条目说明和适用的经验由 brain 按这一刻的局面挑(设计文档 6.2)
            role_levels, field_roles = self._role_tiers(screen, names)
            try:
                text, recalled = self.brain.opening(ep, boxes, ledger=self.ledger, hints=hints, names=names,
                                                    nodes=self.ledger.kinds_near(self._node),
                                                    role_levels=role_levels or None, field_roles=field_roles)
            except TypeError:
                text, recalled = self.brain.opening(ep, boxes, ledger=self.ledger, hints=hints, names=names,
                                                    nodes=self.ledger.kinds_near(self._node))
        else:
            self._set_vision(ep, n, screen, frame.image, boxes, record)
            text, recalled = self.brain.observation(ep, self._results, boxes, screen=screen, hints=hints, names=names)
        endpoint = getattr(self.brain, "endpoint", None)
        profile = endpoint(ep.role) if endpoint else None
        pending = self.trace.pending(n, ts=record.get("ts"), screen=screen, node=self._node, role=ep.role,
                                     episode=ep.id, turn=ep.turns + 1, shot=record.get("shot"),
                                     vision=record.get("vision"), model=profile.name if profile else "",
                                     external=bool(profile and profile.format == "external"))
        if self._model_at is None:
            self._model_at = self._since_step()
        self.current.phase("decide", step=n, screen=screen, node=self._node)
        held = self._held_s()
        try:
            decision = self.brain.decide(ep, text, recalled, on_delta=pending.feed, stop=self._stop)
        except LLMStopped as e:
            raise UserInterrupt(str(e)) from None
        finally:
            pending.close()
        if decision.model_s:     # 等外部 agent 回答时暂停过:暂停的时间不算它想的
            decision.model_s = round(max(0.0, decision.model_s - (self._held_s() - held)), 3)
        record["decision"] = to_jsonable(decision)
        if self._lookups:   # 这一轮(接口模型)或上一轮以来(外部 agent 通过 MCP)查过的资料
            record["decision"]["lookups"], self._lookups = self._lookups, []
        if profile is not None and profile.format == "external":
            from ..llm.external import BRIDGE

            mcp_calls = BRIDGE.drain_calls()
            if mcp_calls:
                record["mcp_calls"] = mcp_calls
        if decision.recalled_ids and self.on_memories_injected is not None:
            try:
                self.on_memories_injected(decision.recalled_ids)
            except Exception as e:  # noqa: BLE001 - 统计写入失败不影响对局
                self.log(f"记录记忆注入次数出错:{type(e).__name__}: {e}")
        records = getattr(ep, "request_records", None)
        if records:
            last = records[-1]
            record["request"] = self.trace.request(
                n, last.get("system") or self.brain.system, last.get("messages") or ep.request_messages,
                tools=last.get("tools"), subrequests=records,
            )
        elif ep.request_messages:
            sent_sys = profile.with_prompt(self.brain.system) if profile is not None else self.brain.system
            record["request"] = self.trace.request(n, sent_sys, ep.request_messages)
        if decision.perception_issues:
            record["perception_issues"] = decision.perception_issues
        if decision.error:
            self.log(f"[{n}] 决策失败:{decision.error}")
            self._sleep(3)
            record["actions"] = ["等待 3s(决策失败,稍后重试)"]
            self._last_sig = sig
            self.trace.write(record)
            return screen
        if decision.run_notes:
            self.ledger.set_direction(decision.run_notes)
            self.current.notes(self.ledger.direction, n)
        if decision.guide:
            self.choose_guide(decision.guide, n)
        self.log(f"[{n}] {screen} | {decision.analysis[:120]}")
        if (decision.actions and all(a.type in ("zoom", "inspect", "recheck") for a in decision.actions)
                and ep.free_looks < FREE_LOOKS):
            # 只看不操作的一轮不占备战决策次数(Codex 2026-11-16:1-1 放大一次、查看两次后就被强制出战)
            ep.free_looks += 1
            ep.max_turns += 1
        if screen == "privilege_choice":
            return self.finish(record, screen, decision.actions, boxes, sig)
        if ep.screen == "prepare" or screen == "prepare":
            return self._finish_prepare(record, decision.actions, boxes, sig, screen)
        return self.finish(record, screen, decision.actions, boxes, sig)

    @measured("marks")
    def _set_vision(self, ep: Episode, step: int, screen: str, image: Image.Image, boxes, record) -> None:
        picture, marks = annotate(image, boxes, screen=screen, shop_open=self.prepare.shop_now(boxes),
                                  equipment=(record.get("state") or {}).get("equipment"),
                                  equipment_top=self.equipment_reader.top if self.equipment_reader is not None else ROW_Y,
                                  items=self._items if screen == "prepare" else None)
        self._vision_marks = {m.id: m for m in marks}
        ep.images = [picture]
        ep.annotation = legend(marks)
        if self._results and any("查看标号" in r for r in self._results):
            ep.annotation += "\n## 查看说明\n" + "\n".join(b.text for b in boxes)
        record["vision"] = [save_image(self.trace.root, f"{step:04d}-marked.jpg", picture)]
        if self._zoom_region is not None:
            x, y, w, h = self._zoom_region
            crop = image.crop((round(x * image.width), round(y * image.height),
                               round((x + w) * image.width), round((y + h) * image.height)))
            zoom = ImageInput.from_pil(crop, label=f"原分辨率局部图:{self._zoom_region}", max_size=None, quality=88)
            ep.images.append(zoom)
            record["vision"].append(save_image(self.trace.root, f"{step:04d}-zoom.jpg", zoom))
            ep.annotation += f"\n另附原分辨率局部图,区域(x,y,宽,高)={self._zoom_region};点击坐标仍相对完整客户区。"
            self._zoom_region = None

    def _finish_prepare(self, record: dict, actions: list[Action], boxes: list[TextBox], sig: set[str],
                        screen: str) -> str:
        if any(a.type == "pause" for a in actions):
            return self.finish(record, screen, actions, boxes, sig)
        self._marks = []
        ep = self.episode
        result = self.prepare.run(actions, boxes, self._board, final=ep is not None and ep.turns >= ep.max_turns,
                                  progress=self._progress(record, actions))
        if any(a.type in ("refresh", "roll") for a in actions) and not self.prepare.shop:
            self._free_refresh = (None, None)
        self._action_times += result.timings
        if result.held:
            self._held_turn()
        if (ep is not None and result.observe and not result.ready and ep.turns >= ep.max_turns
                and ep.grace < GRACE_TURNS):
            # 最后一轮被程序打断(合成后装备栏重排、上场没成功):给模型看一眼结果再出战,不直接强制出战
            ep.grace += 1
            ep.max_turns += 1
        record["actions"] = result.results
        marks = result.marks + self._marks
        if marks:
            record["marks"] = marks
        if self.episode is not None:
            self.episode.done += [r for r in result.results if not r.startswith("等待")]
            self._results = result.results
        for role in result.sold:
            self.ledger.unequip(role)
        for role, item in result.equipped:
            self.ledger.equip(role, item, self.equipment.merge if self.equipment else None)
        self.ledger.items.update(result.seen)
        if result.forced is not None:
            self._forced = result.forced
        for index in result.taken:
            self.ledger.items.pop(index, None)
        if result.ready:
            self._ready_at = time.monotonic()
            if self.episode is not None and self.episode.node and result.lineup():
                self.ledger.node(self.episode.node).lineup = result.lineup()
            hud, seen = self._last_hud, False
            if result.ready_image is not None and hud is not None:
                # 站位和金币按点出战前那一刻的画面读(Codex 2026-11-16:出战前买了 3 张,记录还是操作前的 14;
                # 2026-11-20:ready 和上场一起发时,「出战时前台」写的是回合开头的站位)
                gold = read_gold(result.ready_image, self.ocr)
                if gold is not None:
                    hud = replace(hud, gold=gold)
                board = self._board_at(result.ready_image, hud)
                if board is not None:
                    self._board, seen = board, True
            self._note_lineup(before_ready=seen)
            self._ready_facts = situation.at_ready(self._board, hud,
                                                   (self.prepare.counts or {}).get("front", 4), self.prepare.deployed)
            self.close_episode()
        self._same = 0
        self._last_sig = sig
        self.trace.write(record)
        return screen

    def _note_lineup(self, *, before_ready: bool) -> None:
        """记下这次出战的阵容,并马上写进 meta.json:进程被强制结束时也留得住。出错不影响出战。"""
        if not self._board:
            return
        try:
            self._lineup_seen = run_summary.lineup(
                self._board, node=self._node, level=self.prepare.level, deployed=self.prepare.deployed,
                facts=self._role_facts(), equipped=self.ledger.equipped, trial=self._trial,
                facts_lines=self.ledger.facts, before_ready=before_ready)
            self.trace.meta(summary=self.summary())
        except Exception as e:  # noqa: BLE001 - 只是记录
            self.log(f"记录出战阵容出错:{type(e).__name__}: {e}")

    def summary(self) -> dict:
        """这一局的结构化结果(meta.json 的 summary):最后一次出战的阵容,和到现在为止的攻略、投资、光环、伙伴、词条。
        还没进对局时是空的。攻略记官方 id:G 编号按攻略池的顺序排,池子一变就对不上。"""
        if not self.in_run and self._lineup_seen is None:
            return {}

        def picks(kind: str) -> list[dict]:
            return [{k: v for k, v in p.items() if k != "kind"} for p in self.ledger.picks if p["kind"] == kind]

        g = self._guide
        return {"from_start": self._from_start, "lineup": self._lineup_seen,
                "guide": {"id": g.id, "code": g.code, "title": g.title, "by": "user" if self._assigned is not None else "model"}
                if g is not None else None,
                "guides_used": list(self._guides_used),
                "environment": self.ledger.environment or None,
                "strategies": picks("strategies"), "spotlights": picks("spotlights"),
                "companions": self._companions or ([self.ledger.companion] if self.ledger.companion else []),
                "affixes": dict(self._plane_affixes)}

    # ---------------------------------------------------------------- 一步

    def _progress(self, record: dict, actions: list[Action]) -> Progress | None:
        """模型决策出来的一轮操作:开始执行时把决策和每个操作写进 current.json,执行中逐个更新状态。"""
        if "decision" not in record or not actions:
            return None
        return self.current.act(record["step"], record["decision"], [(action_text(a), a.reason) for a in actions])

    def _held_turn(self) -> None:
        """暂停期间画面变了、操作没做完的这一轮不占决策次数,也不算原地没动。"""
        self._same = 0
        if self.episode is not None:
            self.episode.max_turns += 1

    def finish(self, record: dict, screen: str, actions: list[Action], boxes: list[TextBox], sig: set[str]) -> str:
        if any(a.type == "pause" for a in actions):
            record["actions"] = [action_text(a) for a in actions]
            reason = next((a.reason for a in actions if a.type == "pause"), "") or record.get("safety") or ""
            self.current.phase("pause", step=record.get("step"), screen=screen, node=record.get("node"),
                               reason=reason)
            self.trace.write(record)
            return "pause"
        waiting = bool(actions) and all(a.type == "wait" for a in actions)
        self._same = self._same + 1 if (not waiting and similar(sig, self._last_sig) > 0.85) else 0
        if not waiting:
            self._waits = 0
        self._marks = []
        progress = self._progress(record, actions)
        why = self._hold_action(boxes) if screen == "privilege_choice" and progress is not None else None
        if why:
            results = [why]
            progress.skip_rest()
            self._held_turn()
        elif screen == "privilege_choice":
            try:
                results = self._privilege_actions(actions)
            except ViewChanged as e:
                results = [f"没做完;{e}"]
                self._held_turn()
            if progress is not None:   # 特权面板一次点完,回执和操作对不上号:都算做完,回执合在最后一条
                for i in range(len(actions)):
                    progress.end(i, ";".join(results) if i == len(actions) - 1 else "")
        else:
            results = self.execute(actions, boxes, progress)
        record["actions"] = results
        if self._marks:
            record["marks"] = self._marks
        if "decision" in record and self.episode is not None:
            self.episode.done += [r for r in results if not r.startswith("等待")]
            self._results = results
        self._last_sig = sig
        self.trace.write(record)
        return screen

    def screen_of(self, image, boxes: list[TextBox]) -> str:
        screen = classify(boxes)
        # 战斗中文字有时只认出零星几个:左侧行动值条目能读出数字就算战斗(备战界面的羁绊图标也是金色六边形,只认图标会误判)
        if screen == "other" and has_marker(image) and read_action_value(image, self.ocr) is not None:
            screen = "battle"
        return screen

    def watch_battle(self, n: int, record: dict, sig: set[str]) -> str:
        """战斗交给 BattleWatcher 一直看到结束:期间不存截图、不问模型(大招立绘、特效常被认成别的界面而叫醒模型),
        只记行动值、进度、阵亡和敌方机制提示;结束后在本局经历里记一行。记录里只留进入战斗时的那一张截图。"""
        self.close_episode()
        node = record["node"] or self._node
        self.current.phase("battle", step=n, screen="battle", node=node)
        watcher = BattleWatcher(self.device, self.ocr, classify=lambda im: self.screen_of(im, self.ocr(im)),
                                log=self.log, stop=lambda: self._stop is not None and self._stop.is_set(),
                                paused=self._paused,
                                debug=self.trace.root / "debug")
        report = watcher.run()
        text = report.text()
        av = [a for a, _ in report.curve if a is not None]
        progress = [p for _, p in report.curve if p is not None]
        # 网页上这一步显示最后的行动值、进度和整场小结
        record["battle"] = {"av": av[-1] if av else None, "progress": progress[-1] if progress else None,
                            **report.as_dict()}
        record["battle_summary"] = text
        self._flush_battle()      # 上一场没等到结算页的,先按没读到写进去
        if node:
            facts, self._ready_facts = self._ready_facts, ""
            hud = self._last_hud
            before = (hud.hp if hud is not None and hud.node == node and hud.hp is not None
                      else self._hud_seen[1] if self._hud_seen[0] == node else None)
            self._battle_pending = (node, text + (f";{facts}" if facts else ""), before)
            self._outcome = (None, None)
        self.log(f"[{n}] 战斗{f' {node}' if node else ''}:{text}")
        self._last_sig = sig
        self.trace.write(record)
        return "battle"

    def _end_run(self, boxes: list[TextBox], record: dict, *, leave: bool = False) -> list[Action]:
        """开局后到了整局结算:读胜负、剩余小队生命、对局评价。leave:在整局结算页(有心形和评级的那页),读完点一次
        「下一步」,停在后面的阵容总结页(维护者 2026-12-24);阵容总结页也读一遍,补上结算页没读到的。
        阵容总结之后的伤害统计、回首页留给下一局开局时的旧局结算处理。
        结算页刚出来时评级和「下一步」还没显示(2026-12-06 三局都是),先等按钮出来再点;等不到就按实测位置点。"""
        self._flush_battle()      # 最后一场没等到节点结算页的,也写进经历
        info = settlement_info(boxes)
        if not self.final and self._node:
            self.final = {"node": self._node}
        self.final.update(info)
        self.outcome = info.get("outcome") or self.outcome
        record["note"] = f"对局结束:{final_text(self.final)}"
        record["final"] = dict(self.final)
        if leave and self._leave_tries < LEAVE_TRIES:
            button = find(boxes, "^下一步$")
            if button is None and self._leave_waits < (1 if self._leave_tries else LEAVE_WAITS):
                self._leave_waits += 1
                return [Action(type="wait", seconds=1.0, reason="整局结算页还没显示完")]
            self._leave_tries += 1
            self._leave_waits = 0
            x, y = (float(button.x), float(button.y)) if button is not None else (0.5, 0.832)
            return [Action(type="click", x=x, y=y, reason="结果读完,离开结算页")]
        self.ended = True
        self.log(record["note"])
        return []

    def _leaving(self, record: dict) -> list[Action]:
        """整局结算页点了「下一步」,下一页还没认出来(过场):等一等,一直认不出也结束。不交给模型,也不再点。"""
        if self._leave_waits < LEAVE_WAITS:
            self._leave_waits += 1
            return [Action(type="wait", seconds=1.0, reason="等阵容总结页出来")]
        self.ended = True
        record["note"] = f"对局结束:{final_text(self.final)}"
        self.log(record["note"])
        return []

    def _note_outcome(self, boxes: list[TextBox], record: dict) -> None:
        """结算页(battle_end、node_result)上读胜负和小队生命,留给战斗那一行。"""
        if self._battle_pending is None:
            return
        result, hp = node_outcome(boxes)
        self._outcome = (result or self._outcome[0], hp if hp is not None else self._outcome[1])
        if hp is not None:
            self._note_vitals(hp, None, f"{self._battle_pending[0]} 结算页")
        if result or hp is not None:
            record["outcome"] = {"result": result, "hp": hp}

    @measured("settlement")
    def _read_hp_detail(self, boxes: list[TextBox], record: dict) -> None:
        """输掉的那场在节点结算页点开「小队生命值」右边的「i」,读这一场小队生命的逐项增减(基础伤害、
        未完成进度伤害、长线作战、保险机制……,行数不固定),模型不用再猜扣了多少、保险触发没有(维护者 2026-12-06)。
        打赢(「挑战成功」)时明细只有「长线作战 +2」一行,不点,省时间(维护者 2026-12-06)。"""
        if self._battle_pending is None or self._hp_detail is not None or self._outcome[0] != "负":
            return
        try:
            rows = read_hp_detail(self.device, self.ocr, self.log, boxes, debug=self.trace.root / "debug")
        except UserInterrupt:
            raise
        except Exception as e:  # noqa: BLE001 - 读不出明细不耽误继续
            self.log(f"读小队生命明细出错:{type(e).__name__}: {e}")
            rows = None
        self._hp_detail = rows or []
        if rows:
            record["hp_detail"] = [{"name": r.name, "delta": r.delta, **({"raw": r.raw} if r.delta is None else {})}
                                   for r in rows]
            self.log(f"小队生命明细:{'、'.join(r.text() for r in rows)}")

    @measured("settlement")
    def _read_damage(self, boxes: list[TextBox], record: dict) -> None:
        """节点结算页点开「数据统计」面板读每个人的伤害,算成占比写进战斗那一行(维护者 2026-12-06):
        模型原来不知道谁在打伤害,装备给谁、主 C 是谁、「伤害第一的队员」类投资策略都只能猜。输赢都读。"""
        if self._battle_pending is None or self._damage is not None:
            return
        try:
            # 出战时重读过站位(见 ready 那里),这里的前台、后台就是这场出战的人
            lineup = {s.name for s in self._board or [] if s.zone in ("front", "back") and s.name}
            rows = read_damage(self.device, self.ocr, self.log, boxes, self.portraits, debug=self.trace.root / "debug",
                               lineup=lineup)
        except UserInterrupt:
            raise
        except Exception as e:  # noqa: BLE001 - 读不出伤害不耽误继续
            self.log(f"读伤害统计出错:{type(e).__name__}: {e}")
            rows = None
        self._damage = damage_text(rows) if rows else ""
        if rows:
            record["damage"] = [{"name": r.name, "value": r.value, **({"trait": True} if r.trait else {})} for r in rows]
            record["damage_text"] = self._damage          # 网页结算那一步直接显示这句
            self.log(f"伤害占比:{self._damage}")

    def _note_vitals(self, hp: int | None, gold: int | None, source: str) -> None:
        """记录有明确来源的最新血量和金币读数(备战、结算页、茶歇等任意界面读到都更新)。"""
        if hp is not None:
            self._latest_hp = (hp, source)
        if gold is not None:
            self._latest_gold = (gold, source)

    def _scan_screen_vitals(self, boxes: list[TextBox], screen: str) -> None:
        """非备战界面(茶歇、结算等)如果文字里直接显示了当前小队生命值,同步更新最新读数。"""
        if screen == "prepare":
            return
        for b in boxes:
            m = re.fullmatch(r"小队生命值\D{0,2}(\d{1,3})", b.text.strip())
            if m:
                label = SCREEN_NAMES.get(screen, screen)
                self._note_vitals(int(m.group(1)), None, f"{self._node or '?'} {label}")
                break

    def _choice_vitals_text(self, boxes: list[TextBox]) -> str:
        """选择界面上附的局面数字:优先用最新有来源的血量/金币读数并注明来源,读不到时标明「当前未读到」。"""
        hud = self._last_hud
        parts: list[str] = []
        if hud and hud.node:
            parts.append(f"节点 {hud.node}")
        if self._latest_hp is not None:
            hp, src = self._latest_hp
            parts.append(f"小队生命 最后确认 {hp}({src};当前未读到)")
        elif hud and hud.hp is not None:
            parts.append(f"小队生命 最后确认 {hud.hp}({hud.node or '?'} 备战;当前未读到)")
        else:
            parts.append("小队生命 当前未读到")
        if self._latest_gold is not None:
            gold, src = self._latest_gold
            parts.append(f"金币 最后确认 {gold}({src};当前未读到)")
        elif hud and hud.gold is not None:
            parts.append(f"金币 最后确认 {hud.gold}({hud.node or '?'} 备战;当前未读到)")
        else:
            parts.append("金币 当前未读到")
        if hud:
            if hud.level is not None:
                parts.append(f"等级 {hud.level}")
            if hud.exp:
                parts.append(f"经验 {hud.exp}")
            if hud.deployed:
                parts.append(f"上场 {hud.deployed}")
        return ",".join(parts)

    def insurance_text(self) -> str:
        """保险机制触发过没有,给备战局面和选择界面的「最近一次备战」那一行用。说不准时不写。"""
        if self._insurance:
            return f"保险机制已在 {self._insurance} 触发过"
        if self._from_start and not self._insurance_unsure:
            return "保险机制还没触发"
        return ""

    def _after_text(self) -> str:
        """选择界面上附的「最近一次备战」是战前的数字;那之后打过的一场,把结算页的胜负和小队生命补上。"""
        if self._after is None or self._last_hud is None or self._last_hud.node != self._after[0]:
            return ""
        node, result, hp, detail = self._after
        parts = [result] if result else []
        if hp is not None:
            parts.append(f"小队生命 {hp}" + (f"({detail})" if detail else ""))
        return f"之后打完 {node}:{','.join(parts)}" if parts else ""

    def _flush_battle(self) -> None:
        """把暂存的战斗那一行写进本局经历:在节点结算页读完时写;没等到结算页就在下一次问模型或下一场战斗前写。"""
        if self._battle_pending is None:
            return
        node, text, before = self._battle_pending
        result, after = self._outcome
        rows = self._hp_detail or []
        detail = "、".join(r.text() for r in rows)
        if any("保险" in r.name for r in rows):
            self._insurance = self._insurance or node
        elif result != "胜" and not rows and (after is None or after <= 1):
            self._insurance_unsure = True      # 输了、明细没读出、战后 1 血或没读到:说不准保险用掉没有
        if rows and before is not None and after is not None and all(r.delta is not None for r in rows) \
                and sum(r.delta for r in rows) != after - before:
            self.log(f"小队生命明细合计 {sum(r.delta for r in rows):+d},和战前战后的差 {after - before:+d} 对不上")
        self.ledger.add(battle_line(node, text, result, before, after, detail, self._damage or ""))
        self._after = (node, result, after, detail)
        self._battle_pending, self._outcome, self._hp_detail, self._damage = None, (None, None), None, None

    def _mentor_transition(self, screen: str) -> list[Action] | None:
        """从师光环选完后先等后续页面,过渡备战画面不启动固定流程。"""
        ep = self.episode
        if screen in ("prepare", "mentor") and ep is not None and ep.screen == "spotlight_choice":
            picked = ep.chosen.get("spotlights") or self._picked(ep.done, "spotlights")
            if picked and picked[0] == "从师":
                self.close_episode()
        if screen == "mentor":
            self._mentor_until = 0.0
        if screen == "prepare" and self._mentor_until:
            if time.monotonic() < self._mentor_until:
                return [Action(type="wait", seconds=2, reason="从师光环后等待师父选择页")]
            self._mentor_until = 0.0
            self._notice = "选择了「从师」光环,等待后仍未识别出师父选择页;请核对当前截图。"
        return None

    def step(self, n: int) -> str:
        self._begin_timing()
        record = {"step": n, "ts": time.strftime("%H:%M:%S")}
        try:
            return self._step(n, record)
        except safety.SafetyStop as stop:
            reason = str(stop)
            self.log(f"[{n}] 安全停止:{reason}")
            self.trace.meta(safety_stop=reason)
            record.update(safety=reason, screen=stop.screen, shot=self._shot(n, stop.image),
                          texts=[str(b) for b in stop.boxes])
            Progress(self.current).skip_rest()
            return self.finish(record, stop.screen, [Action(type="pause", reason=reason)], stop.boxes, set())

    def _step(self, n: int, record: dict) -> str:
        frame = self.settle()
        screen, boxes = self._checked_screen(frame.image)
        if screen in IN_RUN and not self.in_run:
            if not self._difficulty_set:
                # 接回的存档、开始时已在对局里、模型手调的难度:不知道实际难度,不记设置的目标(issue #7)
                self.ledger.difficulty = UNKNOWN_DIFFICULTY
                self.trace.meta(difficulty=UNKNOWN_DIFFICULTY)
            self.in_run = True
        if screen in ("run_intro", "environment_choice"):
            self._from_start = True
        if screen == "environment_choice" and not self._env_waited:
            # 刚进投资环境选择时有约 3 秒的特效(维护者告知),等它过去再识别
            self._env_waited = True
            self._sleep(ENV_EFFECT)
            frame = self._grab()
            screen, boxes = self._checked_screen(frame.image)
        if screen in ("environment_choice", "strategy_choice"):
            for _ in range(INVEST_WAITS):       # 三张卡是依次翻出来的,等都出来再交给模型
                if investment_cards(boxes, screen) >= 3:
                    break
                self._sleep(0.5)
                frame = self._grab()
                now, boxes = self._checked_screen(frame.image)
                if now != screen:
                    screen = now
                    break
        if screen == "environment_choice":
            self._track_env_refresh(boxes, n)
        node = node_of(boxes)
        if (node and node != self._node) or screen in CLOSES:
            self._privilege_role = None
            self._bounces = 0
        if (node and node != self._node) or screen in CLOSES | {"tea_break", "equipment_reward", "spotlight_choice"}:
            self._ready_at = 0.0
        if node:
            self._node = node
            self.prepare.node = node
        self._scan_screen_vitals(boxes, screen)
        record.update(screen=screen, node=node, shot=self._shot(n, frame.image), texts=[str(b) for b in boxes])
        sig = text_signature(boxes)
        if self._leave_tries and screen not in ("settlement", "previous_run"):
            self.current.phase("rule", step=n, screen=screen, node=self._node)
            return self.finish(record, screen, self._leaving(record), boxes, sig)
        self._last_screen = screen
        if screen == "prepare" and self.equipment_reader is not None:
            self.equipment_reader.top = grid_top(boxes)   # 「装备追踪中」时装备栏下移;这一步之后的读装备都按它
        if screen == "battle":
            return self.watch_battle(n, record, sig)
        self.current.phase("rule", step=n, screen=screen, node=self._node)
        if self._stop_on_new_plane(node):
            record["note"] = self._stop.describe()   # 没认出首领那场:进了下一个位面就停,不做任何操作
            return self.finish(record, screen, [], boxes, sig)

        actions = self._mentor_transition(screen)
        if actions is None:
            actions = self.reflex(screen, frame.image, boxes, record, sig)
        if actions is not None:
            if screen == "prepare" and shop_state(boxes) is False and find_compose_confirm(frame.image) is None:
                self._on_shop_closed(frame.image, boxes)
            if screen in CLOSES:
                self.close_episode()
            return self.finish(record, screen, actions, boxes, sig)
        return self.decide(n, frame, boxes, screen, record, sig)

    def run(self, opts: RunOptions) -> str:
        started = time.monotonic()
        self._stop = opts.stop
        held = self._held_s()
        for n in range(1, opts.max_steps + 1):
            if opts.stop.is_set():
                return "stopped"
            if time.monotonic() - started - (self._held_s() - held) > opts.max_minutes * 60:   # 暂停的时间不算
                return "timeout"
            try:
                self._hold()
                screen = self.step(n)
            except ViewChanged as e:      # 程序自己的操作做到一半时暂停过、画面变了:下一步重新看
                self.trace.write({"step": n, "note": str(e)})
                continue
            except UserInterrupt as e:
                self.log(f"[{n}] {e}")
                self.trace.write({"step": n, "error": str(e)})
                return "stopped" if opts.stop.is_set() else "interrupted"
            except Exception as e:  # noqa: BLE001 - 单步出错不终止整局,记录后稍等重试
                self.log(f"[{n}] 出错:{type(e).__name__}: {e}")
                self.trace.write({"step": n, "error": f"{type(e).__name__}: {e}"})
                try:
                    self._sleep(3)
                except UserInterrupt:
                    return "stopped" if opts.stop.is_set() else "interrupted"
                continue
            if opts.on_step:
                opts.on_step({"step": n, "screen": screen})
            if screen == "pause":
                return screen
            if self.ended:
                return "settlement"
        return "max_steps"

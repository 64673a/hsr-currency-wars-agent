"""界面决策:一个「回合」(一个备战阶段或一个需要选择的界面)内是多轮对话,回合之间不带对话,只带本局档案。

设计见 docs/TECH_DESIGN.md 6.1。每轮模型调用 act 给出一组操作;程序执行后,把执行结果和新的界面
作为这次工具调用的结果交回,模型接着判断。回合结束后对话丢弃,本局档案(ledger.py)里只留一行摘要。
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError, model_validator

from ..config import ModelEndpoint
from ..knowledge.index import NameIndex, format_entities, format_entity
from ..llm import ImageInput, LLMError, LLMResponse, LLMStopped, Message, ToolSpec, Usage, complete
from ..memory import Cues, Memory, recall
from ..vision.ocr import TextBox
from ..vision.shop import off_shop
from .ledger import LESSONS_TITLE

PROMPTS = Path(__file__).parent / "prompts"
MAX_ACTIONS = 12
ZONES = ("front", "back", "bench")
ZONE_NAMES = {"front": "前台", "back": "后台", "bench": "备战席"}
PREPARE_ONLY = {"buy", "sell", "move", "refresh", "roll", "buy_exp", "ready", "compose", "equip", "open", "take",
                "open_crystals"}
ROLL_REFRESHES = 10     # roll 不填 max_refresh 时最多刷新几次
ROLL_MAX = 30
OVER_PREPARE = {"rail_shop": "开拓商店", "black_market": "黑市商店"}   # 盖在备战界面上、关掉就回到备战的面板
LOOKS = ("zoom", "inspect", "recheck")   # 只看不操作:单独提交,不占决策次数(有上限)
LOOKUP_NAMES = {"guides": "攻略", "guide": "攻略全文", "memory": "经验", "equipment": "攻略常配装备",
                "recipe": "装备配方", "role": "角色详情", "trait": "羁绊详情"}
LOOKUPS = 10     # 一轮决策内部保护上限(不写进提示词,避免压低查资料意愿;查满才提示请调用 act)
LAYERS = {"tactical": "战术", "strategic": "战略", "chooser": "选择"}   # 决策角色 → 经验的 scope


class RollTarget(BaseModel):
    """roll 要找的一张牌:stars 是要凑到几星(场上 + 备战席一星的量够 1/3/9 张),count 是这次买几张(给了就按它)。"""
    name: str = Field(min_length=1)
    stars: int = Field(default=1, ge=1, le=3)
    count: int | None = Field(default=None, ge=1, le=9)


class Action(BaseModel):
    type: str = Field(
        pattern="^(click_text|click|drag|scroll|key|wait|pause|buy|sell|move|refresh|roll|buy_exp|ready|compose|equip|open"
                "|take|open_crystals|zoom|inspect|recheck)$")
    mark: int | None = Field(default=None, ge=1, le=100)
    region: tuple[float, float, float, float] | None = None
    mode: str = Field(default="hover", pattern="^(hover|click)$")
    text: str | None = None
    nth: int = 0
    x: float | None = Field(default=None, ge=0, le=1)
    y: float | None = Field(default=None, ge=0, le=1)
    x2: float | None = Field(default=None, ge=0, le=1)
    y2: float | None = Field(default=None, ge=0, le=1)
    key: str | None = None
    seconds: float | None = Field(default=None, ge=0, le=60)
    notches: int | None = Field(default=None, ge=-30, le=30)  # scroll:正数向上,负数向下
    slot: int | None = Field(default=None, ge=1, le=5)        # buy:商店第几格,从左到右 1~5
    zone: str | None = Field(default=None, pattern="^(front|back|bench|aha)$")   # aha 只用于 equip:交给阿哈
    index: int | None = Field(default=None, ge=1, le=9)       # 格子编号,从左到右从 1 开始
    to_zone: str | None = Field(default=None, pattern="^(front|back|bench)$")
    to_index: int | None = Field(default=None, ge=1, le=9)
    times: int | None = Field(default=None, ge=1, le=20)      # buy_exp:买几次
    level: int | None = Field(default=None, ge=2, le=10)      # buy_exp:连着买到这一级就停(和 times 二选一)
    item: int | None = Field(default=None, ge=1, le=24)       # compose / equip:装备栏第几件
    onto: int | None = Field(default=None, ge=1, le=24)       # compose:拖到第几件上
    targets: list[RollTarget] | None = None                   # roll:要找的牌
    until: str | None = Field(default=None, pattern="^(all|any)$")   # roll:all 全部达成才停(默认),any 任意一个
    keep_gold: int | None = Field(default=None, ge=0, le=999)        # roll、buy、refresh、buy_exp:做完后金币不低于它
    max_refresh: int | None = Field(default=None, ge=1, le=ROLL_MAX)  # roll:最多刷新几次
    stop_min_cost: int | None = Field(default=None, ge=0, le=5)      # roll:刷出达到该费用的角色就停,0 不按费用停
    reason: str = ""

    @model_validator(mode="after")
    def _required(self) -> "Action":
        # 道具只会出现在备战席,提示词里也只要求写 index(和 text),没填 zone 时默认 bench
        if self.type in ("open", "take") and self.zone is None:
            self.zone = "bench"
        need = {"click_text": ["text"], "click": [] if self.mark else ["x", "y"], "drag": ["x", "y", "x2", "y2"], "key": ["key"],
                "zoom": ["region"], "inspect": [] if self.mark else ["x", "y"],
                "buy": ["slot"], "sell": ["zone", "index"], "move": ["zone", "index", "to_zone", "to_index"],
                # compose / equip 的装备可以写编号(item、onto),也可以在 text 里写名字:compose 写成品名,equip 写装备名
                "compose": [] if self.text else ["item", "onto"],
                "equip": ["zone"] + ([] if self.zone == "aha" else ["index"]) + ([] if self.text else ["item"]),
                "open": ["zone", "index"],
                "take": ["zone", "index", "text"]}
        missing = [f for f in need.get(self.type, []) if getattr(self, f) in (None, "") or getattr(self, f) == []]
        if self.type in ("compose", "equip") and missing and "item" in missing:
            missing.append("(或 text 写" + ("成品名" if self.type == "compose" else "装备名") + ")")
        if self.type == "roll" and not (self.targets or self.stop_min_cost):
            missing.append("targets(或 stop_min_cost)")
        if missing:
            raise ValueError(f"{self.type} 操作缺少 {', '.join(missing)}")
        # 原来两个都给时按标号点、坐标被悄悄丢掉:issue #5 里模型想点关闭按钮的坐标,带着一个错的标号,两次点到了付费按钮
        if self.mark is not None and (self.x is not None or self.y is not None) and self.type in ("click", "inspect"):
            raise ValueError(f"{self.type} 的标号 mark 和坐标 x、y 只能二选一:按标号点就不填 x、y,按坐标点就不填 mark")
        if self.type == "buy_exp" and self.times is not None and self.level is not None:
            raise ValueError("buy_exp 的 times(买几次)和 level(买到几级)只能二选一")
        if self.zone == "aha" and self.type != "equip":
            raise ValueError("zone 填 aha 只用于 equip(把阿哈装备交给阿哈)")
        if self.region is not None:
            x, y, w, h = self.region
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1 or y + h > 1:
                raise ValueError("region 必须是客户区内的 x,y,宽,高,范围 0~1")
        return self


def invalid_text(e: ValidationError, raw: object = None, *, limit: int = 5) -> str:
    """act 参数校验失败时给模型的说明:API 模式的重问和 MCP 的报错共用(设计文档 6.5)。
    每条写「哪一个操作的哪个字段:怎么改」,只带出错的那个值(短的),不回显整份输入,也不带英文和链接。"""
    actions = raw.get("actions") if isinstance(raw, dict) else None
    lines = []
    for er in e.errors(include_url=False)[:limit]:
        lines.append(_where(er["loc"], actions) + _how(er))
    more = len(e.errors()) - limit
    return ";".join(lines) + (f";另有 {more} 处" if more > 0 else "")


def _where(loc: tuple, actions) -> str:
    if not loc:
        return ""
    if loc[0] == "actions" and len(loc) >= 2 and isinstance(loc[1], int):
        kind = actions[loc[1]].get("type") if isinstance(actions, list) and loc[1] < len(actions) \
            and isinstance(actions[loc[1]], dict) else None
        head = f"第 {loc[1] + 1} 个操作" + (f"({kind})" if isinstance(kind, str) else "")
        rest = ".".join(str(x + 1) if isinstance(x, int) else str(x) for x in loc[2:])
        return head + (f"的 {rest}" if rest else "") + ":"
    return ".".join(str(x + 1) if isinstance(x, int) else str(x) for x in loc) + ":"


def _how(er: dict) -> str:
    kind, ctx, value = er["type"], er.get("ctx") or {}, er.get("input")
    got = f"(收到 {value!r})" if isinstance(value, (int, float, str)) and len(repr(value)) <= 30 else ""
    if kind == "value_error":
        return str(ctx.get("error") or er["msg"]).removeprefix("Value error, ")
    if kind == "missing":
        return "缺少这一项"
    if kind in ("less_than_equal", "less_than"):
        return f"不能大于 {ctx.get('le', ctx.get('lt'))}{got}"
    if kind in ("greater_than_equal", "greater_than"):
        return f"不能小于 {ctx.get('ge', ctx.get('gt'))}{got}"
    if kind in ("int_parsing", "int_type", "int_from_float"):
        return f"要填整数{got}"
    if kind in ("float_parsing", "float_type"):
        return f"要填数字{got}"
    if kind in ("string_type",):
        return "要填文字"
    if kind in ("list_type",):
        return "要填数组"
    if kind == "string_pattern_mismatch":
        pattern = str(ctx.get("pattern") or "")
        choices = pattern.removeprefix("^(").removesuffix(")$")
        return (f"只能是 {' / '.join(choices.split('|'))}{got}" if pattern.startswith("^(") and "|" in choices
                else f"格式不对{got}")
    if kind == "too_long":
        return f"最多 {ctx.get('max_length')} 项"
    if kind == "too_short":
        return f"至少 {ctx.get('min_length')} 项"
    return er["msg"]


class Note(BaseModel):
    kind: str = "教训"
    title: str
    content: str
    entities: list[str] = []


class ActInput(BaseModel):
    analysis: str
    alternatives: list[str] = Field(default_factory=list, max_length=10)
    actions: list[Action] = Field(min_length=1, max_length=MAX_ACTIONS)
    run_notes: str | None = None
    summary: str | None = None
    guide: str | None = None
    notes: list[Note] = []
    perception_issues: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _observation_actions(self):
        if len(self.actions) > 1 and any(a.type in LOOKS for a in self.actions):
            raise ValueError("zoom、inspect、recheck 要单独提交,取得新观察后再决定操作")
        if any(a.mark is not None for a in self.actions[1:]):
            raise ValueError("标号只对应当前截图,只能用于一组操作的第一项")
        return self


_SLOT = {"type": "string", "enum": list(ZONES)}
_EQUIP_SLOT = {"type": "string", "enum": [*ZONES, "aha"],
               "description": "front 前台 / back 后台 / bench 备战席;equip 把阿哈装备交给阿哈时填 aha(不用 index)"}
ACT_TOOL = ToolSpec(
    name="act",
    description="提交局势判断和要按顺序执行的操作。可以附上其他可行做法。",
    parameters={
        "type": "object",
        "properties": {
            "analysis": {"type": "string", "description": "局势:你对当前局面的判断和依据"},
            "alternatives": {"type": "array", "items": {"type": "string"},
                             "description": "可选。自行决定是否填写其他可行做法,每条一句话说明做法和结论"},
            "actions": {
                "type": "array", "minItems": 1, "maxItems": MAX_ACTIONS,
                "description": "按顺序执行的操作列表。zoom、inspect、recheck 必须单独提交(一次只含这一项),取得新观察后再决定操作;标号 mark 只能用于第一项",
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["buy", "sell", "move", "refresh", "roll", "buy_exp", "ready",
                                                            "compose", "equip", "open", "take", "open_crystals",
                                                            "click_text", "click", "drag",
                                                            "scroll", "key", "wait", "pause", "zoom", "inspect",
                                                            "recheck"],
                                 "description": "操作类型。zoom、inspect、recheck 必须单独提交,不能与其他操作同组"},
                        "mark": {"type": "integer", "minimum": 1, "maximum": 100,
                                 "description": "click、inspect 的截图标号;和 x、y 二选一"},
                        "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
                        "mode": {"type": "string", "enum": ["hover", "click"]},
                        "slot": {"type": "integer"}, "zone": _EQUIP_SLOT, "index": {"type": "integer"},
                        "to_zone": _SLOT, "to_index": {"type": "integer"}, "times": {"type": "integer"},
                        "level": {"type": "integer", "minimum": 2, "maximum": 10,
                                  "description": "buy_exp 可选:连着买到这一级就停,和 times 二选一"},
                        "item": {"type": "integer"}, "onto": {"type": "integer"},
                        "text": {"type": "string",
                                 "description": "click_text 要点的文字;take 选项名;equip 装备名;compose 要合成的成品名"},
                        "nth": {"type": "integer"},
                        "x": {"type": "number"}, "y": {"type": "number"},
                        "x2": {"type": "number"}, "y2": {"type": "number"},
                        "key": {"type": "string"}, "seconds": {"type": "number"}, "notches": {"type": "integer"},
                        "targets": {"type": "array", "items": {"type": "object", "properties": {
                            "name": {"type": "string"}, "stars": {"type": "integer", "minimum": 1, "maximum": 3},
                            "count": {"type": "integer", "minimum": 1, "maximum": 9}}, "required": ["name"]}},
                        "until": {"type": "string", "enum": ["all", "any"]},
                        "keep_gold": {"type": "integer", "minimum": 0,
                                      "description": "roll、buy、refresh、buy_exp 可选:做完后金币不低于它,不够就不做"},
                        "max_refresh": {"type": "integer", "minimum": 1, "maximum": ROLL_MAX},
                        "stop_min_cost": {"type": "integer", "minimum": 0, "maximum": 5,
                                          "description": "roll 可选:刷新后出现达到该费用的角色就停下不买;填 0 不按费用停(不填时 7 级及以下 4 费、8 级 5 费,9 级起不按费用停)"},
                        "reason": {"type": "string", "description": "这个操作的理由"},
                    },
                    "required": ["type", "reason"],
                },
            },
            "run_notes": {"type": "string", "description": "整体改写你的本局笔记(不超过 800 字,写本局方向、计划和本局条件;可选)"},
            "perception_issues": {"type": "array", "items": {"type": "string"},
                                  "description": "程序识别与截图不一致或不确定的地方,只记录问题,不直接改写事实"},
            "summary": {"type": "string", "description": "回合小结:在结束这个回合的那次 act 里填(备战阶段带 ready 的那次、"
                        "选择界面做出最终选择的那次),写这一回合做了什么、为什么、接下来打算什么,不超过 200 字;"
                        "会记进本局经历,之后的回合都能看到"},
            "guide": {"type": "string", "description": "把攻略目录里的某一篇挂在当前状态里时,填攻略目录里的编号(如 G3);填「无」取消(可选)"},
            "notes": {
                "type": "array",
                "description": "只记录跨局可复用的机制、打法或教训(会存成记忆草稿供审阅);本局方向、计划和本局条件请写 run_notes(可选)",
                "items": {"type": "object", "properties": {
                    "kind": {"type": "string", "enum": ["机制", "打法", "教训"]}, "title": {"type": "string"},
                    "content": {"type": "string"}, "entities": {"type": "array", "items": {"type": "string"}}},
                    "required": ["title", "content"]},
            },
        },
        "required": ["analysis", "actions"],
    },
)


# 查资料单独做成工具(2026-11-18):放在 act 里时模型一次都没用过。说明只写资料覆盖什么,不写什么时候该查
LOOKUP_TOOL = ToolSpec(
    name="lookup",
    description=("查资料,不操作游戏,结果直接返回。what 选查什么,query 填关键词或编号:"
                 "guides 按角色、羁绊、投资环境、节奏或主 C 费用查玩家分享的阵容攻略(多个词用空格分开),返回最多 8 篇摘要和编号;"
                 "guide 按攻略编号看全文(作者思路、前期中期和最终阵容、装备顺序、推荐投资策略);"
                 "memory 按关键词查经验原文(多个词用空格分开);"
                 "equipment 按角色名查他在攻略最终阵容里常配的装备;"
                 "recipe 按装备成品名查合成材料,多个名字用空格分开;"
                 "role 按角色名查全部星级的前后台完整技能与数值(多个名字用空格分开);"
                 "trait 按羁绊名查完整档位和术语说明(多个名字用空格分开)。"),
    parameters={
        "type": "object",
        "properties": {
            "what": {"type": "string", "enum": list(LOOKUP_NAMES)},
            "query": {"type": "string"},
        },
        "required": ["what", "query"],
    },
)


def load_rules(path: Path) -> str:
    if not path.exists():
        return "(暂无)"
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if "【待核实】" not in ln]
    return "\n".join(lines).strip()


def _label(line: str, section: str) -> str:
    """一行的名字:「- 前台:1号 ……」→ 前台,「道具栏(右上角……):……」→ 道具栏;说不出名字的用所在小标题。"""
    if line.startswith("节点 "):
        return "节点、生命、金币、等级"
    head = re.split(r"[:(]", line.removeprefix("- "), maxsplit=1)[0].strip()
    return head if head and len(head) <= 12 and head != line.removeprefix("- ").strip() else section


def _parse_view_lines(text: str) -> list[tuple[str, str, str]]:
    """把局面块拆成 (section, label, line) 列表,跳过标题和空行。"""
    items: list[tuple[str, str, str]] = []
    lines = text.splitlines()
    section = ""
    for i, line in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if line.startswith("## ") or (line.endswith(":") and nxt.startswith("- ")):
            section = re.split(r"[(:]", line.removeprefix("## "), maxsplit=1)[0].strip()
            continue
        if not line.strip():
            continue
        items.append((section, _label(line, section), line))
    return items


def view_delta(prev: str, now: str) -> str:
    """回合内后续轮的局面块:只留和上一轮不同的行,变了的行带上所属的小标题;相同的只报名字,消失的明确列出。"""
    if not prev:
        return now
    prev_items = _parse_view_lines(prev)
    old = {line for _, _, line in prev_items}
    lines = now.splitlines()
    out: list[str] = []
    same: list[str] = []
    now_lines: set[str] = set()
    now_labels: set[tuple[str, str]] = set()
    section, header = "", None
    for i, line in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if line.startswith("## ") or (line.endswith(":") and nxt.startswith("- ")):
            section = re.split(r"[(:]", line.removeprefix("## "), maxsplit=1)[0].strip()
            header = line
            continue
        if not line.strip():
            continue
        now_lines.add(line)
        name = _label(line, section)
        now_labels.add((section, name))
        if line in old:
            if name and name not in same:
                same.append(name)
            continue
        if header is not None:
            out.append(header)
            header = None
        out.append(line)
    removed: list[str] = []
    for sec, label, line in prev_items:
        if line in now_lines or (sec, label) in now_labels:
            continue
        tag = label or line
        if tag not in removed:
            removed.append(tag)
    if removed:
        out.append("(相比上一轮已移除:" + "、".join(removed) + ")")
    if same:
        out.append("(和上一轮相同,没再列出:" + "、".join(same) + ")")
    return "\n".join(out)


@dataclass
class Episode:
    """一个回合的对话。key 用来判断下一步是不是还在同一个回合里。"""

    id: int
    key: tuple
    screen: str
    node: str | None
    role: str                       # 用哪个决策层的模型:tactical / strategic / chooser / navigator
    max_turns: int
    messages: list[Message] = field(default_factory=list)
    turns: int = 0
    pending: list[str] = field(default_factory=list)   # 等待执行结果的工具调用 id
    done: list[str] = field(default_factory=list)      # 本回合执行过的操作(给回合摘要)
    seen: set[str] = field(default_factory=set)        # 这段对话里已经给过描述的条目(外部 agent 整局共用一份)
    lessons: set[str] = field(default_factory=set)     # 这段对话里已经给过原文的经验编号(外部 agent 整局共用一份)
    book: Any = None                                   # 本局档案(RunLedger):新出现的条目也追加进去
    waiting: bool = False                              # 上一轮模型只让等待
    cache_at: int = 0                                  # 第一条消息里本局经历的长度(在这里断开打缓存标记)
    summary: str = ""                                  # 模型写的回合小结(最近一次)
    analysis: str = ""                                 # 模型最近一次的判断(没写小结时代替)
    images: list[ImageInput] = field(default_factory=list)
    snapshot: str = ""
    annotation: str = ""
    view: str = ""                                     # 上一轮发出去的完整局面块(界面提示、识别的局面、标号表)
    last_screen: str = ""                              # 上一轮的界面类型(切换界面时发完整局面)
    last_annotation: str = ""                          # 上一轮的标号对照表(标号变化时发完整局面)
    last_look_only: bool = False                       # 上一轮是否只做了 zoom/inspect/recheck(不贴新条目)
    request_messages: list[Message] = field(default_factory=list)
    request_records: list[dict[str, Any]] = field(default_factory=list)   # 这一轮决策里的每个子请求(lookup、撤回重问、网络重试)
    recalled_ids: list[str] = field(default_factory=list)                 # 这一轮注入的记忆 id(供 mark_injected)
    chosen: dict[str, tuple[str, str]] = field(default_factory=dict)
    spotlight_role: str = ""
    free_looks: int = 0                                # 只做了 zoom / inspect 的轮数(不占决策次数,有上限)
    grace: int = 0                                     # 最后一轮操作被打断(合成后重排、操作没成功)后多给的一轮

    @property
    def last_turn(self) -> bool:
        return self.turns + 1 >= self.max_turns


@dataclass
class Decision:
    analysis: str
    actions: list[Action]
    run_notes: str | None
    notes: list[Note]
    prompt: str                    # 这一轮发给模型的新内容(开场或执行结果 + 新界面)
    response: LLMResponse | None
    recalled: list[str] = field(default_factory=list)
    recalled_ids: list[str] = field(default_factory=list)
    usage: Usage | None = None     # 本轮所有子请求汇总用量(单次请求时等于 response.usage)
    error: str = ""
    episode: int = 0
    turn: int = 0
    role: str = ""
    guide: str | None = None       # 模型改选的攻略(候选编号或标题)
    summary: str | None = None     # 回合小结
    perception_issues: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)   # 不选的其他做法(只写结论)
    # 这一轮所有请求的总用时和次数:查资料、输出无效重问的几次都算(response.latency_s 只是最后一次)
    model_s: float = 0.0
    requests: int = 0
    withdrawn: list[dict[str, Any]] = field(default_factory=list)   # 撤回的无效回复(只记进对局记录,方便排查)


PIN_FREE = "可以把一篇攻略挂上:act 的 guide 字段填攻略编号,这篇的全文会一直显示在当前状态里,之后不用再查;换一篇填新的编号,填「无」取消。"


def pin_text(assigned=None) -> str:
    """查资料一节里挂攻略的说明。用户开局指定了攻略(2026-11-24 维护者要求)时这局按它打,模型换不了。"""
    if assigned is None:
        return PIN_FREE
    return (f"这局用户指定按攻略 {assigned.code}「{assigned.title}」打,全文一直显示在当前状态里:前期、中期、最终阵容,"
            "站位,装备和推荐投资策略以它为准;商店没刷到它要的角色时先用手上的角色过渡,往它的阵容靠。这局 guide 字段不起作用。")


def is_generic_memory(m: Memory) -> bool:
    """无触发条件且不限位面的已采纳记忆属于通用经验,整段放进系统提示词,不再每回合重复注入。"""
    return m.status == "approved" and m.triggers.empty() and not m.triggers.planes


def _lesson_body(m: Memory) -> str:
    body = "\n  ".join(line.strip() for line in m.content.strip().splitlines())
    return f"- [{m.kind}] {m.title}\n  {body}"


def system_prompt(rules: str, memories: list[Memory], guides=None, assigned=None) -> tuple[str, dict[str, Memory]]:
    """系统提示词和已采纳记忆表。无触发条件的通用经验整段放进系统提示词(整局不变、可缓存);
    带触发条件的经验在对上局面时由程序附上原文,其余可用 lookup memory 按关键词查。展示给模型的文本不带 M 编号。"""
    approved = [m for m in memories if m.status == "approved"]
    codes = {m.id: m for m in approved}
    generics = [m for m in approved if is_generic_memory(m)]
    if generics:
        general_block = (
            "## 通用经验\n\n"
            "维护者和过去对局整理的常规经验,只供参考,请结合当前局面判断(其余按条件触发的经验会在对上局面时附上,也可用 lookup memory 按关键词查):\n\n"
            + "\n".join(_lesson_body(m) for m in generics)
        )
    else:
        general_block = ""
    from ..knowledge.guides import directory_line

    guide_list = "\n".join(directory_line(g) for g in guides.guides) \
        if guides is not None and guides.guides else "(攻略没有开启)"
    text = ((PROMPTS / "system.md").read_text(encoding="utf-8")
            .replace("{general_memories}", general_block)
            .replace("{guides}", guide_list).replace("{pin}", pin_text(assigned))
            .replace("{rules}", rules))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text, codes


class ScreenAgent:
    def __init__(self, endpoints: ModelEndpoint | dict[str, ModelEndpoint], index: NameIndex,
                 memories: list[Memory], rules: str, guides=None, assigned=None):
        self.endpoints = endpoints if isinstance(endpoints, dict) else {"default": endpoints}
        self.index = index
        self.memories = memories
        self.system, self.memory_codes = system_prompt(rules, memories, guides, assigned)
        self.memory_by_id = {m.id: code for code, m in self.memory_codes.items()}
        # 查资料:Runner 接上(what, query) -> 结果文字;没接时 lookup 工具返回「没有可查的资料」
        self.lookup_handler: Callable[[str, str], str] | None = None

    def lookup_memory(self, query: str, top: int = 3) -> str:
        """按关键词(或记忆 id)查经验原文。关键词按空格分开,标题、内容、触发条件里对上越多越靠前。"""
        q = query.strip()
        if q in self.memory_codes:
            found = [(q, self.memory_codes[q])]
        else:
            words = [w for w in re.split(r"[\s,，、;；]+", q) if w]
            scored = []
            for idx, (mid, m) in enumerate(self.memory_codes.items()):
                text = " ".join([m.content, *m.triggers.entities, *m.triggers.nodes, *m.triggers.screens])
                hit = sum(2 if w in m.title else 1 if w in text else 0 for w in words)   # 标题里对上的排前面
                if hit:
                    scored.append((-hit, idx, mid, m))
            found = [(mid, m) for *_, mid, m in sorted(scored)[:top]]
        if not found:
            return f"没有找到和「{query}」相关的经验"
        return "\n".join(f"[{m.kind}] {m.title}\n{m.content.strip()}" for _, m in found)

    def recall(self, cues: Cues) -> list[tuple[str, Memory]]:
        """按触发条件挑当前适用的条件经验(无触发条件的通用经验已常驻系统提示词,不重复召回)。"""
        hits = recall(list(self.memory_codes.values()), cues, include_generic=False)
        return [(r.memory.id, r.memory) for r in hits]

    @staticmethod
    def lesson_text(code: str, m: Memory) -> str:
        return _lesson_body(m)

    def endpoint(self, role: str) -> ModelEndpoint:
        return self.endpoints.get(role) or self.endpoints["default"]

    # ---------------------------------------------------------------- 发给模型的内容

    def _entry_key(self, e) -> str:
        """同名条目跨类别撞名(如星徽装备与同名投资策略)时带类别前缀,不撞名时直接用原名。"""
        get = getattr(self.index, "get", None)
        if get is not None and len(get(e.name)) > 1:
            return f"{e.kind}:{e.name}"
        return e.name

    def _get_typed(self, name: str, kind: str | None = None) -> list:
        get = getattr(self.index, "get", lambda n: [])
        if kind is None:
            return get(name)
        try:
            return get(name, kind=kind)
        except TypeError:
            return [e for e in get(name) if e.kind == kind]

    def _link_for_screen(self, texts: list[str], screen: str) -> list:
        """界面文字链接条目:备战界面不匹配未选的投资策略/环境/光环,避免星徽和同名金色投资策略撞名。"""
        exclude = {"augments", "portals", "spotlights"} if screen == "prepare" else None
        try:
            return self.index.link(texts, exclude_kinds=exclude)
        except TypeError:
            items = self.index.link(texts)
            return [e for e in items if not exclude or e.kind not in exclude]

    def _entities(self, boxes: list[TextBox], names: list[str] | None, episode: Episode) -> tuple[str, set[str]]:
        """界面上这段对话里还没给过说明的条目;有本局档案时同时存进档案。
        与开场一致:不展开来自界面文字(商店卡面)的羁绊全文。"""
        found = [e for e in self._link_for_screen([b.text for b in boxes] + (names or []), episode.screen)
                 if e.kind != "traits" and self._entry_key(e) not in episode.seen]
        if episode.book is not None:
            for e in found:
                episode.book.add_entry(self._entry_key(e), format_entities([e]))
        episode.seen.update(self._entry_key(e) for e in found)
        return (format_entities(found) if found else ""), {e.name for e in found}

    @staticmethod
    def _brief_role_entry(e) -> str:
        """光环界面用精简角色行:只保留费用、站位、定位和羁绊,省略长技能描述与攻略统计。"""
        head = e.text.split("。", 1)[0]
        return f"- [角色] {e.name}:{head}"

    def _relevant(self, book, boxes: list[TextBox], names: list[str] | None, *,
                  plane: int | None = None, screen: str = "prepare",
                  role_levels: dict[str, str] | None = None,
                  field_roles: set[str] | None = None) -> list[str]:
        """当前相关的条目(设计文档 6.2):
        - prepare / supply / 专属商店:界面条目(角色按 role_levels 分级发送)+ 场上角色羁绊和凑到最低档的羁绊
          + kept(环境/策略/光环/装备/道具) + 笔记提到的角色和装备;
        - encounter_choice:只带当前界面选项相关条目;
        - environment_choice / strategy_choice:只带候选环境/策略(及显式传入的 names),不带全棋盘装备与笔记全文;
        - spotlight_choice / spotlight_replace:带候选光环、可能当主角的场上角色(精简版)与相关羁绊,不带全棋盘装备全文。"""
        out: list[str] = []

        def take(e, *, text_override: str | None = None, key_suffix: str = "", level: str = "full") -> None:
            key = self._entry_key(e) + key_suffix
            rendered = text_override or format_entity(e, level)
            if hasattr(book, "set_entry"):
                book.set_entry(key, rendered, level=level)
            else:
                book.add_entry(key, rendered)
            if key not in out:
                out.append(key)

        if screen == "encounter_choice":
            for e in self._link_for_screen([b.text for b in boxes] + (names or []), screen):
                if e.kind not in ("traits", "roles", "equipment"):
                    take(e)
            return out

        if screen in ("environment_choice", "strategy_choice"):
            wanted_box = {"portals"} if screen == "environment_choice" else {"augments"}
            for e in self._link_for_screen([b.text for b in boxes], screen):
                if e.kind in wanted_box:
                    take(e)
            for e in self._link_for_screen(names or [], screen):
                if e.kind != "traits":
                    take(e)
            return out

        if screen in ("spotlight_choice", "spotlight_replace"):
            for e in self._link_for_screen([b.text for b in boxes] + (names or []), screen):
                if e.kind == "spotlights":
                    take(e)
                elif e.kind == "roles":
                    take(e, text_override=self._brief_role_entry(e), key_suffix="#brief", level="brief")
                    for trait in getattr(e, "links", ()):
                        for t in self._get_typed(trait, "traits"):
                            take(t)
            for s in book.spotlights:
                for e in self._get_typed(s, "spotlights"):
                    take(e)
            return out

        levels = role_levels or {}
        field_norm = {re.sub(r"[·•・]", "·", r) for r in field_roles} if field_roles is not None else None
        levels_norm = {re.sub(r"[·•・]", "·", k): v for k, v in levels.items()}

        def role_level(name: str) -> str:
            if not levels_norm:
                return "full"
            return levels_norm.get(re.sub(r"[·•・]", "·", name), "full")

        board_roles = [e for e in self._link_for_screen(names or [], screen) if e.kind == "roles"]
        board = {e.name for e in board_roles}
        trait_counts: Counter = Counter(t for e in board_roles for t in getattr(e, "links", ()))
        for items in (getattr(book, "equipped", None) or {}).values():
            for item in items:
                for ent in self._get_typed(item, "equipment"):
                    m = re.search(r"装备者加入【(.+?)】羁绊", ent.text)
                    if m:
                        trait_counts[m.group(1)] += 1
        # 场上角色自带的羁绊集合(用于无论哪个位面都不展开备战席杂牌的未凑齐羁绊)
        field_traits: set[str] | None = None
        if field_norm is not None:
            field_traits = {t for e in board_roles if re.sub(r"[·•・]", "·", e.name) in field_norm
                            for t in getattr(e, "links", ())}
        for e in self._link_for_screen([b.text for b in boxes] + (names or []), screen):
            # 羁绊跟着角色走:界面上的羁绊名多是商店卡面上的标签,只带场上和备战席角色的(下面展开)
            if e.kind == "traits":
                continue
            lv = role_level(e.name) if e.kind == "roles" else "full"
            take(e, level=lv)
            if e.name in board:                   # 商店里的角色不展开羁绊,买了再说
                for trait in getattr(e, "links", ()):
                    for t in self._get_typed(trait, "traits"):
                        need = getattr(t, "min_tier", 0)
                        if field_traits is not None:
                            # 只要不是场上角色的羁绊且连最低档都凑不齐(备战席杂牌),任何位面都不展开全文
                            if t.name not in field_traits and need > 1 and trait_counts[t.name] < need:
                                continue
                        elif plane is not None and plane >= 2 and need > 1 and trait_counts[t.name] < need:
                            continue
                        take(t)
        kept = book.kept_typed() if hasattr(book, "kept_typed") else [(None, n) for n in book.kept()]
        for kind, name in kept:
            if kind is None and name in book.entries and name not in out:
                out.append(name)
            for e in self._get_typed(name, kind):
                take(e)
        # 笔记里提到的名字只拉角色和装备,不拉羁绊全文(写「不走能量」不会把能量羁绊拉回来)
        for e in getattr(self.index, "mentions", lambda text: [])(book.direction):
            if e.kind in ("roles", "equipment"):
                lv = role_level(e.name) if e.kind == "roles" else "full"
                take(e, level=lv)
        return out

    @staticmethod
    def _plane(node: str | None) -> int | None:
        m = re.match(r"^(\d+)-", node or "")
        return int(m.group(1)) if m else None

    def opening(self, episode: Episode, boxes: list[TextBox], *, ledger, hints: str = "",
                names: list[str] | None = None, nodes: set[str] | None = None,
                role_levels: dict[str, str] | None = None,
                field_roles: set[str] | None = None) -> tuple[str, list[str]]:
        """回合的第一条消息:本局档案 + 当前界面。nodes 是当前和下一个节点的类型(经验按它触发)。
        返回(文字, 附上的经验「编号 标题」)。

        ledger 是本局档案(RunLedger)时(设计文档 6.2):新出现的条目说明、第一次想起的经验追加进档案,
        档案渲染出来就带着当前相关、当前适用的那部分。ledger 是字符串时把条目和经验放在当前界面后面。"""
        book = ledger if hasattr(ledger, "render") else None
        external = self.endpoint(episode.role).format == "external"
        plane = self._plane(episode.node)
        # 想起经验的线索不看商店卡面:卡面上的角色和羁绊标签(星期日的「开拓银轨」、遐蝶的「黄金大饭店」)
        # 会把场上没有的东西的经验叫出来(2026-11-20 那局每回合都附上开拓商店、黄金大饭店的经验)。条目说明照旧带商店的
        texts = [b.text for b in off_shop(boxes)]
        present = {e.name for e in self.index.link(texts + (names or []))}
        shop_only = {e.name for e in self.index.link([b.text for b in boxes])} - present
        if book is not None:
            episode.book = book
            book.relevant = self._relevant(book, boxes, names, plane=plane, screen=episode.screen,
                                           role_levels=role_levels, field_roles=field_roles)
            # 这段对话里给过说明的:API 每个回合是新对话,就是这次开场带上的当前相关条目;
            # 外部 agent 保留整局对话,收到过的都算(和档案共用一份,回合中途新给的也记进去)
            episode.seen = book.delivered_entries if external else set(book.relevant)
            described = ""
            rel_names = {k.split(":", 1)[1] if ":" in k and not k.startswith("道具:") else k for k in book.relevant}
            present |= {n for n in rel_names if n not in shop_only} | {n for n in (book.environment, book.companion) if n}
            texts += [book.intro, *book.facts]      # 开局界面、位面词条等原文里出现的名字(怪物词条「能量逃逸」等)
        else:
            described, _ = self._entities(boxes, names, episode)
        hits = self.recall(Cues(entities=present, texts=[t for t in texts if t], nodes=set(nodes or ()),
                                screen=episode.screen, layer=LAYERS.get(episode.role), plane=plane))
        if book is not None:
            # 每个回合开场都按这一刻的局面重新判断适用的经验,不再适用的退出当前输入(档案里留着)
            for code, m in hits:
                book.add_lesson(code, self.lesson_text(code, m))
            book.active = [code for code, _ in hits]
            episode.lessons = book.lessons_sent if external else set(book.active)
            episode.cache_at = book.stable_len()
            # 选策略、遭遇、主角光环界面不买新角色,角色条目保留技能说明但省掉攻略统计
            with_stats = episode.screen in ("prepare", "supply", "environment_choice", "rail_shop", "black_market")
            head = [book.render_delta() if external else book.render(with_stats=with_stats)]
            episode.snapshot = book.render()
        else:
            episode.lessons = {code for code, _ in hits}
            head = [ledger]
        view = episode.annotation or "## 界面文字(坐标, 文字)\n" + "\n".join(str(b) for b in boxes)
        episode.view = (hints + "\n" + view) if hints else view
        episode.last_screen = episode.screen
        episode.last_annotation = episode.annotation
        parts = head + [
            f"## 当前界面\n程序判断的界面类型:{episode.screen}" + (f"\n{hints}" if hints else ""),
            view,
        ]
        if book is None:
            if described:
                parts.append("## 界面上出现的条目\n" + described)
            if hits:
                parts.append(LESSONS_TITLE + "\n" + "\n".join(self.lesson_text(c, m) for c, m in hits))
        parts.append(self._ask(episode))
        text = "\n\n".join(p for p in parts if p)
        if book is not None:
            episode.snapshot += "\n\n" + "\n\n".join(parts[len(head):])
        episode.recalled_ids = [m.id for _, m in hits]
        return text, [f"[{m.kind}] {m.title}" for _, m in hits]

    def observation(self, episode: Episode, results: list[str], boxes: list[TextBox], *, screen: str,
                    hints: str = "", names: list[str] | None = None) -> tuple[str, list[str]]:
        """回合内后续每轮:上一组操作的执行结果 + 现在的界面。新出现的条目(刷新商店后的角色、合成出的装备等)
        对上了经验的触发条件、这段对话里还没给过的,把经验原文一起附上。返回(文字, 附上的经验「编号 标题」)。"""
        if episode.last_look_only:
            described, new = "", set()
        else:
            described, new = self._entities(boxes, names, episode)
        view = episode.annotation or "## 界面文字(坐标, 文字)\n" + "\n".join(str(b) for b in boxes)
        full = (hints + "\n" + view) if hints else view
        # 回合内后续轮只发和上一轮不同的行(设计文档 6.2;2026-11-19 报告 P1-7);
        # 界面类型变了或标号表变了时发完整局面,避免模型依据旧标号或旧界面残片判断
        if screen != episode.last_screen or episode.annotation != episode.last_annotation:
            changed = full
        else:
            changed = view_delta(episode.view, full)
        episode.view = full
        episode.last_screen = screen
        episode.last_annotation = episode.annotation
        parts = ["## 执行结果\n" + ("\n".join(f"- {r}" for r in results) or "(没有执行任何操作)"),
                 f"## 现在的界面\n程序判断的界面类型:{screen}" + (f"\n{changed}" if changed else "")]
        whole = parts[:1] + [f"## 现在的界面\n程序判断的界面类型:{screen}\n{full}"]
        if described:
            parts.append("## 新出现的条目\n" + described)
        # 商店刷新出来的角色给说明,但不拿来想起经验(同 opening)
        new &= {e.name for e in self.index.link([b.text for b in off_shop(boxes)] + (names or []))}
        hits = [(c, m) for c, m in self.recall(Cues(entities=new, layer=LAYERS.get(episode.role),
                                                    plane=self._plane(episode.node)))
                if c not in episode.lessons] if new else []
        if hits:
            parts.append(LESSONS_TITLE.replace("## 相关经验", "## 新对上的经验") + "\n"
                         + "\n".join(self.lesson_text(c, m) for c, m in hits))
            episode.lessons.update(c for c, _ in hits)
            if episode.book is not None:
                for code, m in hits:
                    episode.book.add_lesson(code, self.lesson_text(code, m))
                    if code not in episode.book.active:
                        episode.book.active.append(code)
        parts.append(self._ask(episode))
        if episode.book is not None:   # 压缩上下文后靠 snapshot 恢复,要完整的局面
            episode.snapshot = episode.book.render() + "\n\n" + "\n\n".join(whole + parts[2:])
            if stats := episode.book.render_equipment_stats(delta=True):
                parts.insert(2, stats)
        text = "\n\n".join(parts)
        episode.recalled_ids = [m.id for _, m in hits]
        return text, [f"[{m.kind}] {m.title}" for _, m in hits]

    @staticmethod
    def _ask(episode: Episode) -> str:
        if episode.screen == "prepare" and episode.last_turn:
            return ("这是本备战阶段最后一次决策:请把要做的事一次做完,以 ready 结束,并写回合小结(summary)。"
                    "这一轮的操作有没成功的,程序不会出战,之后会直接出战。")
        return "请判断当前局面,调用 act 给出下一步操作。"

    # ---------------------------------------------------------------- 调用模型

    def decide(self, episode: Episode, text: str, recalled: list[str] | None = None,
               on_delta: Callable[[str, str], None] | None = None,
               stop: threading.Event | None = None) -> Decision:
        """把 text 交给模型(回合内有待回复的工具调用时作为它的结果),返回模型的决定。

        on_delta 收模型边想边写的片段(流式,网页上实时显示);输出不合法重问时会再从 reset 开始。
        接口调用失败时这一轮作废,回合的对话恢复原样,下次重新问。
        输出不合法时撤回那次回复、换成一句错误说明再问;最后写对了连说明也删掉,两次都不对就留着说明。
        """
        snapshot = (list(episode.messages), list(episode.pending), episode.turns)
        if episode.pending:
            episode.messages += [Message(role="tool", tool_call_id=cid,
                                         content=text if i == 0 else "没有执行(每轮只执行第一个 act;查资料要单独调用 lookup)",
                                         images=episode.images if i == 0 else [], snapshot=episode.snapshot if i == 0 else "")
                                 for i, cid in enumerate(episode.pending)]
            episode.pending = []
        else:
            episode.messages.append(Message(role="user", content=text,
                                            images=episode.images, snapshot=episode.snapshot,
                                            cache_at=0 if episode.messages else episode.cache_at))
        episode.turns += 1
        endpoint = self.endpoint(episode.role)
        base = dict(prompt=text, recalled=recalled or [], recalled_ids=list(episode.recalled_ids),
                    episode=episode.id, turn=episode.turns, role=episode.role)
        episode.request_records = []
        resp: LLMResponse | None = None
        total_usage: Usage | None = None
        last_error = ""
        note: Message | None = None    # 撤回无效回复后留下的错误说明(重问时给模型看)
        withdrawn: list[dict[str, Any]] = []
        tries, looks, requests = 0, 0, 0
        started = time.monotonic()
        tools = [ACT_TOOL, LOOKUP_TOOL]
        tools_dump = [t.model_dump() for t in tools]
        sent_system = endpoint.with_prompt(self.system)

        def done(d: Decision) -> Decision:
            d.model_s, d.requests, d.withdrawn = round(time.monotonic() - started, 3), requests, withdrawn
            d.usage = total_usage or (d.response.usage if d.response else None)
            return d

        while tries < 2:  # 输出不合法时带着错误重问一次;查资料的几轮不算
            if getattr(stop, "paused", False):    # 对局暂停:已经发出去的让它答完,不再发新的
                stop.hold()
            if stop is not None and stop.is_set():
                episode.messages, episode.pending, episode.turns = snapshot
                raise LLMStopped("对局已停止")
            sent_messages = list(episode.messages)
            try:
                episode.request_messages = sent_messages
                requests += 1
                resp = complete(endpoint, self.system, episode.messages, tools, on_delta=on_delta, stop=stop)
            except LLMStopped:
                episode.messages, episode.pending, episode.turns = snapshot
                raise
            except LLMError as e:
                episode.request_records.append({
                    "kind": "error", "system": sent_system, "tools": tools_dump, "messages": sent_messages,
                    "error": str(e),
                })
                episode.messages, episode.pending, episode.turns = snapshot
                return done(Decision("", [], None, [], response=None, error=str(e), **base))
            total_usage = (total_usage + resp.usage) if total_usage is not None else resp.usage
            sub: dict[str, Any] = {
                "kind": "act", "system": sent_system, "tools": tools_dump, "messages": sent_messages,
                "attempts": resp.attempts, "latency_s": resp.latency_s, "usage": resp.usage.model_dump(),
            }
            episode.request_records.append(sub)
            episode.messages.append(resp.as_message())
            asked = [c for c in resp.tool_calls if c.name == "lookup"]
            if asked and not any(c.name == "act" for c in resp.tool_calls):
                sub["kind"] = "lookup"
                if looks >= LOOKUPS:
                    tries += 1              # 查满了还在查:按一次无效输出算,免得一直查下去
                    last_error = f"这一轮查资料已经 {LOOKUPS} 次,还在调用 lookup,没有调用 act"
                for c in resp.tool_calls:   # 每个工具调用都要有结果
                    if c.name == "lookup" and looks < LOOKUPS and not c.parse_error:
                        looks += 1
                        what, query = str(c.arguments.get("what") or ""), str(c.arguments.get("query") or "")
                        out = self.lookup_handler(what, query) if self.lookup_handler else "没有可查的资料"
                        if on_delta:
                            on_delta("lookup", f"查{LOOKUP_NAMES.get(what, what)}:{query}")
                    elif c.name == "lookup":
                        out = c.parse_error or f"这一轮查资料已经 {LOOKUPS} 次了,请调用 act 给出操作。"
                    else:
                        out = "没有执行"
                    episode.messages.append(Message(role="tool", tool_call_id=c.id, content=out))
                continue
            tries += 1
            calls = [c for c in resp.tool_calls if c.name == "act"]
            ids = [c.id for c in resp.tool_calls]
            call = calls[0] if calls else None
            if call is None or call.parse_error:
                last_error = call.parse_error if call else "没有调用 act 工具"
            else:
                try:
                    data = ActInput.model_validate(call.arguments)
                    wrong = [a.type for a in data.actions if a.type in PREPARE_ONLY] if episode.screen != "prepare" else []
                    if wrong:
                        over = OVER_PREPARE.get(episode.screen)
                        # 2026-12-07 那局在开拓商店里发「关掉商店 + 买经验 + 出战」被撤回,原来只说只能在备战界面用
                        raise ValueError(f"{'、'.join(wrong)} 只能在备战界面使用" + (
                            f":{over}盖在备战界面上,这一组只发关掉它的点击,回到备战界面后程序会把局面交给你,再发这些操作"
                            if over else ""))
                    episode.pending = [call.id] + [i for i in ids if i != call.id]
                    episode.waiting = all(a.type == "wait" for a in data.actions)
                    episode.last_look_only = all(a.type in LOOKS for a in data.actions)
                    episode.analysis = data.analysis
                    if data.summary:
                        episode.summary = data.summary.strip()[:200]
                    episode.messages = [m for m in episode.messages if m is not note]   # 写对了,错误说明也不再留
                    return done(Decision(data.analysis, data.actions, data.run_notes, data.notes, response=resp,
                                         guide=data.guide, summary=data.summary, perception_issues=data.perception_issues,
                                         alternatives=[a.strip() for a in data.alternatives if a.strip()], **base))
                except ValidationError as e:
                    last_error = invalid_text(e, call.arguments)
                except ValueError as e:
                    last_error = str(e)
            sub["kind"] = "retry_invalid"
            sub["error"] = last_error
            # 撤回这次无效的回复,只留一句错误说明:错的回复留在对话里,模型会照着同一种写法接着错
            # (2026-11-30 DeepSeek 把 actions 写进了 analysis,之后的回复都照抄这种写法,1-3 备战连着 3 轮没执行)
            episode.messages.pop()
            withdrawn.append({"error": last_error, "text": resp.text, "reasoning": resp.reasoning,
                              "tool_calls": [c.model_dump(exclude_none=True) for c in resp.tool_calls]})
            episode.messages = [m for m in episode.messages if m is not note]
            note = Message(role="user", content=f"上一次回复无效,已撤回:{last_error}。请重新调用 act。")
            episode.messages.append(note)
        return done(Decision("", [], None, [], response=resp, error=last_error, **base))


def _f(v: float | None) -> str:
    return "?" if v is None else f"{v:.3f}"


def slot_text(zone: str | None, index: int | None) -> str:
    if zone == "aha":
        return "阿哈"
    return f"{ZONE_NAMES.get(zone or '', zone)}{index}号"


def _keep(a: Action) -> str:
    return f"(保底 {a.keep_gold} 金)" if a.keep_gold is not None else ""


def action_text(a: Action) -> str:
    match a.type:
        case "buy":
            return f"买商店第 {a.slot} 格" + _keep(a)
        case "sell":
            return f"卖掉{slot_text(a.zone, a.index)}"
        case "move":
            return f"{slot_text(a.zone, a.index)} → {slot_text(a.to_zone, a.to_index)}"
        case "refresh":
            return "刷新商店" + _keep(a)
        case "roll":
            want = "、".join(f"{t.name}" + (f"×{t.count}" if t.count else f" {t.stars}星" if t.stars > 1 else "")
                            for t in a.targets or [])
            extras = []
            if a.stop_min_cost == 0:
                extras.append("不按费用停")
            elif a.stop_min_cost is not None:
                extras.append(f"遇{a.stop_min_cost}费+停")
            mode = (("任意一个就停" if a.until == "any" else "全部找到才停") + ",") if a.targets else ""
            extra = (",".join(extras) + ",") if extras else ""
            head = f"D 牌找 {want}" if want else "D 牌"
            return (f"{head}({mode}{extra}保底 {a.keep_gold or 0} 金,"
                    f"最多刷新 {min(a.max_refresh or ROLL_REFRESHES, ROLL_MAX)} 次)")
        case "buy_exp":
            return (f"买经验到 {a.level} 级" if a.level else f"买经验 ×{a.times or 1}") + _keep(a)
        case "ready":
            return "出战"
        case "compose":
            return f"合成「{a.text}」" if a.text else f"合成装备 {a.item}号 + {a.onto}号"
        case "equip":
            return f"装备「{a.text}」→ {slot_text(a.zone, a.index)}" if a.text else \
                f"装备 {a.item}号 → {slot_text(a.zone, a.index)}"
        case "open":
            return f"看{slot_text(a.zone, a.index)}道具里的选项"
        case "take":
            return f"从{slot_text(a.zone, a.index)}的道具里拿「{a.text}」"
        case "open_crystals":
            return "开启晶矿"
        case "click_text":
            return f"点击「{a.text}」" + (f"(第{a.nth + 1}个)" if a.nth else "")
        case "click":
            return f"点击标号 {a.mark}" if a.mark else f"点击 ({_f(a.x)},{_f(a.y)})"
        case "zoom":
            return f"放大区域 {a.region}"
        case "inspect":
            return f"查看标号 {a.mark}({a.mode})" if a.mark else f"查看 ({_f(a.x)},{_f(a.y)})({a.mode})"
        case "recheck":
            return "复查(重新截图识别)"
        case "drag":
            return f"拖拽 ({_f(a.x)},{_f(a.y)})→({_f(a.x2)},{_f(a.y2)})"
        case "scroll":
            return f"滚轮 {a.notches or -3:+d} 格 @({a.x or 0.5:.3f},{a.y or 0.5:.3f})"
        case "key":
            return f"按键 {a.key}"
        case "wait":
            return f"等待 {a.seconds or 3}s"
        case _:
            return "暂停"


def to_jsonable(d: Decision) -> dict[str, Any]:
    r = d.response
    usage = d.usage or (r.usage if r else None)
    return {"analysis": d.analysis, "alternatives": d.alternatives,
            "actions": [a.model_dump(exclude_none=True) for a in d.actions],
            "run_notes": d.run_notes, "notes": [n.model_dump() for n in d.notes], "recalled": d.recalled,
            **({"recalled_ids": d.recalled_ids} if d.recalled_ids else {}),
            "error": d.error, "reasoning": r.reasoning if r else "", "usage": usage.model_dump() if usage else None,
            "latency_s": r.latency_s if r else None, "model_s": d.model_s, "requests": d.requests,
            "model": r.model if r else "",
            "episode": d.episode, "turn": d.turn, "role": d.role, "prompt": d.prompt, "guide": d.guide,
            "summary": d.summary, "perception_issues": d.perception_issues,
            **({"withdrawn": d.withdrawn} if d.withdrawn else {})}

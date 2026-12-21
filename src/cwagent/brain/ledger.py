"""本局档案:跨回合需要记住的信息,每个回合开头交给模型。

- 本局经历:只往后追加、写下就不再改。每个回合结束时程序记一行(做了什么 + 模型自己写的回合小结),
  战斗结果、开局信息、本局学到的教训也记在这里。保留整局所有回合(维护者要求),一局大约 60~90 个回合、
  两三万字。它放在回合第一条消息的最前面,只增不改,有利于前缀稳定(能不能命中缓存还看厂商)。
- 整局已知事实:程序从界面读到的,出现新事实时追加,放在经历后面(追加时不打断经历这段前缀)。
- 条目说明、相关经验:档案里留全(整局见过、想起过的都在),每个回合开场只发当前相关、当前适用的那部分
  (2026-11-18:原来只加不删,没选的投资环境、商店里没买的角色一直带到局末)。经验 2026-11-19 起又由程序按触发条件
  主动附上(维护者:2026-11-18 那局上了试用昔涟,模型没去查「要戴永动机」那条);攻略仍由模型用 lookup 自己查。
- 当前状态:模型挂上的攻略、角色身上的装备、没开的道具、模型的笔记,随时会变,放在最后。

设计见 docs/TECH_DESIGN.md 6.1、6.2。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..knowledge.index import strip_guide_stats

from ..vision.equipment import HACK_MOD, family

MAX_LINE = 600       # 本局经历每条最长
MAX_DIRECTION = 800
LESSONS_TITLE = "## 相关经验(程序按经验的触发条件和当前局面挑的原文;可能不完整或有错,结合局面判断)"

# 位面详情里节点说明开头的名字 → 节点类型(记忆的 triggers.nodes 用这些英文名)。
# 只看节点号后面紧跟的名字:「1-8 幕后茶歇 特殊的奖励节点……」后文里也有「奖励节点」,不能按全文匹配
NODE_LINE = re.compile(r".{0,4}?([1-3]-\d{1,2})\s+(\S+)(.*)")   # 节点号前最多几个读出来的图标字
NODE_LABELS = (("首领节点", "boss"), ("遭遇节点", "encounter"), ("战斗节点", "battle"), ("奖励节点", "reward"),
               ("补给", "supply"), ("投资策略", "strategy"), ("幕后茶歇", "tea_break"))


def node_types(lines: list[str]) -> dict[str, set[str]]:
    """位面详情里每个节点的说明行 → {节点号: 类型}。

    实机的说明行如「1-1 奖励节点 难度较低的节点……」「1-3 投资策略 ……选择完毕后将继续备战【战斗节点】。」;
    投资策略选完还要打一场战斗,所以同时算 battle。认不出名字的节点不收。
    行首可能多读出图标的字(实机位面 3「■ 3-7 首领节点 ……」、位面 1「电 1-6 战斗节点 ……」),跳过行首几个字。
    """
    out: dict[str, set[str]] = {}
    for line in lines:
        m = NODE_LINE.match(line)
        if not m:
            continue
        node, label, rest = m.groups()
        types = {t for key, t in NODE_LABELS if label.startswith(key)}
        if "strategy" in types and "战斗节点" in rest:
            types.add("battle")
        if types:
            out[node] = types
    return out


def next_node(node: str) -> str | None:
    m = re.fullmatch(r"([1-3])-(\d{1,2})", node or "")
    return f"{m.group(1)}-{int(m.group(2)) + 1}" if m else None


@dataclass
class NodeRecord:
    """当前节点的信息,回合结束时写进本局经历。"""
    node: str
    start: str = ""          # 进入备战时的数字(生命、金币、等级……)
    lineup: str = ""         # 出战时的阵容
    logged: bool = False     # 进场数字已经写进本局经历


@dataclass
class RunLedger:
    difficulty: str = ""
    companion: str = ""
    intro: str = ""                                          # 开局界面上的首领、怪物词条等原文
    plane_nodes: str = ""                                    # 本位面的节点序列(程序在位面开始时收集)
    node_kinds: dict[str, set[str]] = field(default_factory=dict)   # 节点号 → 类型(reward、battle……),给记忆检索
    node_briefs: dict[str, str] = field(default_factory=dict)       # 节点号 → 类型与标记(如 奖励节点、首领节点、主角光环)
    direction: str = ""                                      # 对局方向与计划(模型写)
    equipped: dict[str, list[str]] = field(default_factory=dict)   # 角色 → 程序给他装上的装备
    simple_items: set[str] = field(default_factory=set)            # 简易装备名(渲染已穿装备时标注「简易」,提醒再装会合成)
    items: dict[int, tuple[str, list[str]]] = field(default_factory=dict)   # 备战席几号的道具:(名字, 看过的选项)
    environment: str = ""                                    # 这局选的投资环境(给攻略打分用)
    guide: str = ""                                          # 当前参考的攻略(卡片文字)
    guide_fixed: bool = False                                # 攻略是用户开局指定的(模型换不了)
    nodes: dict[str, NodeRecord] = field(default_factory=dict)
    history: list[str] = field(default_factory=list)         # 本局经历,只追加
    facts: list[str] = field(default_factory=list)           # 整局已知事实:程序从界面读到的(开局、位面节点与词条、拿到的投资)
    # 条目说明和经验:档案里留全,开场只发当前那部分(设计文档 6.2)
    entries: dict[str, str] = field(default_factory=dict)    # 条目名 → 官方描述(整局见过的都留着)
    entry_levels: dict[str, str] = field(default_factory=dict)  # 条目名 → 当前存入的详细级别(brief/front/back/full)
    relevant: list[str] = field(default_factory=list)        # 当前相关的条目名(回合开场时重算)
    lessons: dict[str, str] = field(default_factory=dict)    # 经验编号 → 原文(整局想起过的都留着)
    active: list[str] = field(default_factory=list)          # 当前适用的经验编号(回合开场时重新判断)
    strategies: list[str] = field(default_factory=list)      # 拿到的投资策略
    spotlights: list[str] = field(default_factory=list)      # 选过的主角光环
    held: list[str] = field(default_factory=list)            # 道具栏里的道具(最近一次读到的)
    equipment_stats: list[str] = field(default_factory=list)  # 外部 agent 的常配装备统计,攻略池在局内固定
    delivered: dict[str, int] = field(default_factory=dict)  # 外部 agent 已接收的经历、事实和装备统计条数
    updated_facts: list[str] = field(default_factory=list)   # 已发给外部 agent 后被原位更正的事实
    delivered_entries: set[str] = field(default_factory=set)        # 外部 agent 收到过说明的条目
    delivered_levels: dict[str, set[str]] = field(default_factory=dict)  # 外部 agent 已收到过的条目级别(支持由浅入深补发)
    delivered_lessons: tuple[str, ...] = ()                  # 外部 agent 上次收到的当前适用经验
    lessons_sent: set[str] = field(default_factory=set)      # 外部 agent 收到过原文的经验
    delivered_state: dict[str, str] = field(default_factory=dict)   # 外部 agent 上次收到的当前状态各小节

    def node(self, name: str) -> NodeRecord:
        if name not in self.nodes:
            self.nodes[name] = NodeRecord(name)
        return self.nodes[name]

    def add(self, text: str) -> None:
        """往本局经历里追加一条。写下就不再改,保证前缀缓存。"""
        text = text.strip()
        if text:
            self.history.append(text[:MAX_LINE])

    def add_fact(self, text: str, *, replace_prefix: str = "") -> bool:
        """整局已知事实追加一条(和已有的完全相同就不加)。replace_prefix 非空时覆盖同前缀的旧行(如开局界面重复 OCR)。"""
        text = text.strip()[:MAX_LINE * 2]
        if not text:
            return False
        if replace_prefix:
            for i, old in enumerate(self.facts):
                if old.startswith(replace_prefix):
                    if old == text:
                        return False
                    self.facts[i] = text
                    if i < self.delivered.get("facts", 0) and text not in self.updated_facts:
                        self.updated_facts.append(text)
                    return True
        if text in self.facts:
            return False
        self.facts.append(text)
        return True

    def add_entry(self, name: str, text: str, *, level: str = "full") -> bool:
        """条目说明存进档案(已有同级或更全的就不动;若从 brief 升级或换面则更新)。返回是否写入/更新。"""
        if not name:
            return False
        if name not in self.entries:
            self.entries[name] = text.strip()
            self.entry_levels[name] = level
            return True
        return False

    def set_entry(self, name: str, text: str, *, level: str = "full") -> None:
        """按当前回合需要的级别更新条目展示(API 模式每回合重算分级;MCP 模式据此决定是否升级补发)。"""
        if not name:
            return
        self.entries[name] = text.strip()
        self.entry_levels[name] = level

    @staticmethod
    def _level_covered(sent: set[str], want: str) -> bool:
        if not sent:
            return False
        if "full" in sent:
            return True
        if want == "brief":
            return True
        return want in sent

    def add_lesson(self, code: str, text: str) -> bool:
        if not code or code in self.lessons:
            return False
        self.lessons[code] = text.strip()
        return True

    def kept_typed(self) -> list[tuple[str | None, str]]:
        """不在界面上也一直相关的条目,带类别以免星徽和同名投资策略撞名。
        道具的说明在档案里的名字是「道具:名字」(程序从道具图鉴写进去的)。"""
        out: list[tuple[str | None, str]] = []
        seen: set[tuple[str | None, str]] = set()

        def put(kind: str | None, name: str) -> None:
            if name and (kind, name) not in seen:
                seen.add((kind, name))
                out.append((kind, name))

        if self.environment:
            put("portals", self.environment)
        for s in self.strategies:
            put("augments", s)
        for s in self.spotlights:
            put("spotlights", s)
        for items in self.equipped.values():
            for item in items:
                put("equipment", family(item))
        for name, _ in self.items.values():
            put(None, name)
        for n in self.held:
            put(None, f"道具:{n}")
        return out

    def kept(self) -> list[str]:
        """兼容旧调用:返回不在界面上也一直相关的条目名。"""
        return list(dict.fromkeys(name for _, name in self.kept_typed()))

    def kinds_near(self, node: str | None) -> set[str]:
        """当前节点和下一个节点的类型(记忆按「当前或下一个节点」触发,设计文档 3.6)。"""
        if not node:
            return set()
        return self.node_kinds.get(node, set()) | self.node_kinds.get(next_node(node) or "", set())

    def final_node(self, node: str | None) -> bool:
        """本局最后一个节点:第三位面的首领节点,而且收集到的第三位面节点里没有比它靠后的。
        不能只看「下一个节点号没收集到」:收集偶尔漏掉中间的节点(2026-12-18 那局漏了 3-2,3-1 一连 6 轮
        被说成最后一个节点,告诉模型金币道具之后都用不上);首领节点没收集到时宁可不说。"""
        m = re.fullmatch(r"3-(\d{1,2})", node or "")
        if m is None or "boss" not in self.node_kinds.get(node, ()):
            return False
        later = (re.fullmatch(r"3-(\d{1,2})", k) for k in self.node_kinds)
        return not any(k is not None and int(k.group(1)) > int(m.group(1)) for k in later)

    def node_brief(self, node: str | None) -> str:
        """节点号对应的简明类型与标记(优先位面详情读到的,没读到时按 node_kinds 兜底)。"""
        if not node:
            return ""
        if node in self.node_briefs:
            return self.node_briefs[node]
        kinds = self.node_kinds.get(node)
        if not kinds:
            return ""
        return "、".join(label for label, key in NODE_LABELS if key in kinds)

    def equip(self, role: str, item: str, combine=None) -> None:
        """程序执行 equip 成功后记一笔。一个角色最多穿 3 件(规则卡),多出来的说明前面的记录已经过期,只留最近 3 件。
        combine(a, b) 给出两件简易装备合成的进阶装备:角色身上已有一件简易装备时,再装一件会直接合成(维护者 2026-11-18)。
        骇客改件穿上后显示在银狼头像左上角,不占这 3 件,身上只有一件。"""
        items = self.equipped.setdefault(role, [])
        if item == HACK_MOD:
            if item not in items:
                items.append(item)
            return
        for i, have in enumerate(items):
            product = combine(have, item) if combine else None
            if product:
                items[i] = product
                return
        items.append(item)
        while sum(i != HACK_MOD for i in items) > 3:
            items.remove(next(i for i in items if i != HACK_MOD))

    def unequip(self, role: str | None = None, *, item: str | None = None) -> None:
        """删除指定的穿戴记录；拆装目标不明时清空全部记录。"""
        if item is not None:
            items = self.equipped.get(role) if role else None
            if items and item in items:
                items.remove(item)
                if not items:
                    self.equipped.pop(role, None)
        elif role is None:
            self.equipped.clear()
        else:
            self.equipped.pop(role, None)

    def set_direction(self, text: str) -> None:
        self.direction = text.strip()[:MAX_DIRECTION]

    def render_facts(self) -> str:
        head = "## 整局已知事实(程序从游戏界面读到的,出现新事实时追加)\n- 难度 " + (self.difficulty or "?")
        return head + "".join(f"\n- {f}" for f in self.facts)

    def render_history(self) -> str:
        head = "## 本局经历(程序记录 + 你写的回合小结,从旧到新)"
        return head + ("".join(f"\n- {h}" for h in self.history) if self.history else "\n(还没有)")

    def stable_len(self) -> int:
        """本局经历之后的缓存边界:经历只往后加,下个回合开头到这里为止的旧内容不变。"""
        return len(self.render_history())

    history_len = stable_len   # 旧名字

    def _format_item(self, item: str) -> str:
        return f"{item}(简易)" if family(item) in self.simple_items else item

    def state_sections(self) -> list[tuple[str, str]]:
        """当前状态的各小节:(标题, 内容)。"""
        out = []
        if self.guide:
            out.append(("用户指定的攻略(这局按它打)" if self.guide_fixed else "你挂上的攻略(在 guide 字段改,填「无」取消)",
                        self.guide))
        if self.equipped:
            out.append(("程序给角色穿上的装备(只记程序执行的 equip;用拆装道具、卖掉角色后会清掉,其他变化以截图为准)",
                        "\n".join(f"- {r}:{'、'.join(self._format_item(i) for i in items)}"
                                  for r, items in self.equipped.items())))
        if self.items:
            out.append(("备战席里还没开的道具(程序看过的选项)", "\n".join(
                f"- 备战席{i}号 {name}:{'、'.join(opts)}" for i, (name, opts) in sorted(self.items.items()))))
        out.append(("我的笔记(只有你能改:在 run_notes 里整体改写)", self.direction or "(还没写)"))
        return out

    def render_state(self) -> str:
        return "## 当前状态\n" + "\n\n".join(f"### {t}\n{c}" for t, c in self.state_sections())

    def fact_described(self, name: str) -> bool:
        """投资环境、投资策略、主角光环在「整局已知事实」里已经带完整官方描述时,不在「条目说明」里重复贴一遍;
        奇遇伙伴在详情页读到本局真实效果后,不再发知识库里其他局的可能变体。"""
        entry = self.entries.get(name, "")
        if entry.startswith("- [奇遇] "):
            if any(f.startswith("本局奇遇伙伴(详情页读到):") for f in self.facts):
                return True
            return False
        if not entry.startswith(("- [投资环境] ", "- [投资策略] ", "- [主角光环] ")):
            return False
        display = name.split(":", 1)[1] if ":" in name and not name.startswith("道具:") else name
        prefix = f"{display}:"
        pos = entry.find(prefix)
        body = entry[pos + len(prefix):].strip() if pos >= 0 else ""
        return bool(body) and any(display in f and body in f for f in self.facts)

    def render_entries(self, *, with_stats: bool = True) -> str:
        current = []
        for n in self.relevant:
            if n not in self.entries or self.fact_described(n):
                continue
            text = self.entries[n]
            current.append(text if with_stats else strip_guide_stats(text))
        return "## 条目说明(和当前局面相关的官方描述)\n" + "\n".join(current) if current else ""

    def render_lessons(self) -> str:
        current = [self.lessons[c] for c in self.active if c in self.lessons]
        return (LESSONS_TITLE + "\n" + "\n".join(current)) if current else ""

    def add_equipment_stats(self, rows: list[str]) -> None:
        for row in rows:
            if row not in self.equipment_stats:
                self.equipment_stats.append(row)

    def render_equipment_stats(self, *, delta: bool = False) -> str:
        """常配装备独立于当前装备栏,快照保留本局已见的统计。"""
        rows = self.equipment_stats
        if delta and rows:
            rows = rows[self.delivered.get("equipment_stats", 0):]
            self.delivered["equipment_stats"] = len(self.equipment_stats)
        if not rows:
            return ""
        return "## 攻略常配装备(本局见过的角色,数字是配这件的篇数)\n" + "\n".join(rows)

    def render(self, *, with_stats: bool = True) -> str:
        """从稳定到易变:本局经历(只追加)、整局已知事实(偶尔追加)、当前相关的条目说明和经验、当前状态。"""
        parts = [self.render_history(), self.render_facts(), self.render_entries(with_stats=with_stats),
                 self.render_equipment_stats(), self.render_lessons(), self.render_state()]
        return "\n\n".join(p for p in parts if p)

    def render_delta(self) -> str:
        """外部 agent 保留历史对话,这里只交付上次之后的变化:新增的经历和事实、还没收到过的当前相关条目、
        变了的适用经验(明确说哪些不再适用:它已经收到的旧经验不会因为这边换了列表就消失);当前状态只发变了的小节。"""
        parts = []
        if not self.delivered:
            parts.append("## 本局\n难度 " + (self.difficulty or "?"))
        for key, title in (("history", "新增经历"), ("facts", "新增已知事实")):
            items = getattr(self, key)
            start = self.delivered.get(key, 0)
            if len(items) > start:
                parts.append(f"## {title}\n" + "\n".join(items[start:]))
            self.delivered[key] = len(items)
        if self.updated_facts:
            parts.append("## 更正已知事实\n" + "\n".join(self.updated_facts))
            self.updated_facts.clear()
        new = []
        for n in self.relevant:
            if n not in self.entries or self.fact_described(n):
                continue
            want = self.entry_levels.get(n, "full")
            sent = self.delivered_levels.get(n)
            if sent is None and n in self.delivered_entries:
                sent = {"full"}
            if not self._level_covered(sent or set(), want):
                new.append(n)
        if new:
            parts.append("## 新条目说明\n" + "\n".join(self.entries[n] for n in new))
            for n in new:
                self.delivered_entries.add(n)
                self.delivered_levels.setdefault(n, set()).add(self.entry_levels.get(n, "full"))
        if stats := self.render_equipment_stats(delta=True):
            parts.append(stats)
        active = tuple(c for c in self.active if c in self.lessons)
        if active != self.delivered_lessons:
            prev_set = set(self.delivered_lessons)
            cur_set = set(active)
            added = [c for c in active if c not in prev_set]
            removed = [c for c in self.delivered_lessons if c not in cur_set]
            lines = []
            for c in added:
                if c not in self.lessons_sent:
                    lines.append(self.lessons[c])
                else:
                    lines.append(self.lessons[c].splitlines()[0] + "(再次适用,原文之前给过)")
            for c in removed:
                head = self.lessons[c].splitlines()[0].removeprefix("- ") if c in self.lessons else c
                lines.append(f"- 不再适用:{head}")
            if lines:
                parts.append("## 适用经验变更(其余之前给过的适用经验不变)\n" + "\n".join(lines))
            self.lessons_sent.update(added)
            self.delivered_lessons = active
        sections = self.state_sections()
        changed = [(t, c) for t, c in sections if self.delivered_state.get(t) != c]
        gone = [t for t in self.delivered_state if t not in {t for t, _ in sections}]
        self.delivered_state = dict(sections)
        if changed or gone:
            parts.append("## 当前状态(只列有变化的小节,其余和之前相同)\n" + "\n\n".join(
                [f"### {t}\n{c}" for t, c in changed] + [f"### {t}\n(已清空)" for t in gone]))
        else:
            parts.append("## 当前状态\n(和之前相同)")
        return "\n\n".join(parts)


def _parse_node_line(line: str) -> tuple[str, str, list[str], str] | None:
    """解析位面详情里的节点说明行 → (节点号, 节点类型名, 画面标记列表, 本局效果)。"""
    m = NODE_LINE.match(line)
    if not m:
        return None
    node, label, rest = m.groups()
    marks = [k for k in ("狂化状态", "主角光环") if k in rest]
    if "继续备战【战斗节点】" in rest:
        marks.append("选完打战斗")
    effect = re.search(r"本局效果[:：](.+?)(?:$|\s{2})", rest)
    return node, label, marks, (effect.group(1).strip() if effect else "")


def node_briefs(lines: list[str]) -> dict[str, str]:
    """位面详情的节点说明行 → {节点号: 类型与标记},给备战界面的当前/下一节点标注用。"""
    out: dict[str, str] = {}
    for line in lines:
        parsed = _parse_node_line(line)
        if not parsed:
            continue
        node, label, marks, effect = parsed
        text = "、".join([label, *marks])
        out[node] = text + (f"[{effect}]" if effect else "")
    return out


def compact_node(line: str) -> str:
    """位面详情的节点说明行压成一小段:节点号 + 名字 + 画面上的标记(狂化状态、主角光环、奇遇伙伴带来的效果)。
    说明正文(「难度较低的节点,拥有无限的行动值……」)每局都一样,放进规则卡,这里不重复。"""
    parsed = _parse_node_line(line)
    if not parsed:
        return line.strip()[:40]
    node, label, marks, effect = parsed
    text = f"{node} {label}" + (f"({'、'.join(marks)})" if marks else "")
    return text + (f"[{effect}]" if effect else "")

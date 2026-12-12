"""名字索引:从界面上的文字里认出知识库里的条目(实体链接),附上官方描述。"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .build import KIND_NAMES
from .pool import GuidePool, pool_cards
from .role_skills import format_role_skills

LINK_KINDS = ("portals", "augments", "spotlights", "companions", "equipment", "roles", "traits")
PARTNERS = 4          # 搭配最多列几个
_GUIDE_STATS_RE = re.compile(r"\(攻略:[^\n]+\)$")
_NAME_DOTS = str.maketrans("•・", "··")


@dataclass(frozen=True)
class Entity:
    kind: str
    name: str
    text: str  # 给模型看的一段说明(角色默认为 full 版)
    links: tuple[str, ...] = ()   # 相关条目:角色的羁绊(当前相关的条目说明要带上场上角色的羁绊)
    min_tier: int = 0             # 羁绊的最低激活档位人数(非羁绊为 0)
    variants: dict[str, str] = field(default_factory=dict)  # 角色分级视图:brief / front / back / full

    def render(self, level: str = "full") -> str:
        return self.variants.get(level) or self.text


def strip_guide_stats(text: str) -> str:
    """去掉角色条目说明末尾的「(攻略:...)」紧凑统计(非买牌/选人界面省略,保留全部技能描述)。"""
    return _GUIDE_STATS_RE.sub("", text)


def _role_variant(d: dict, stats: str = "", *, level: str = "full") -> str:
    tags = "、".join(d.get("tags") or []) or "未标注"
    traits = "、".join(t["name"] for t in d.get("traits") or [])
    head = f"{d['cost']}费 {d['position']},定位 {tags},羁绊 {traits}"
    suffix = f"({stats})" if stats else ""
    if level == "brief":
        return head + suffix
    sn = d.get("skill_numbers")
    if isinstance(sn, dict) and (sn.get("front") or sn.get("back") or sn.get("star_stats")):
        body = format_role_skills(sn, side=level, position=d.get("position", ""))
        return f"{head}。{body}{suffix}" if body else f"{head}{suffix}"
    # 还没有数值数据时平滑退回官方定性描述
    skills = ";".join(f"{s['position']}「{s['name']}」〔{'、'.join(s.get('tags') or []) or '?'}〕:"
                      f"{s['stars'][0]['desc'] if s['stars'] else ''}" for s in d.get("skills") or [])
    return f"{head}。{skills}{suffix}" if skills else f"{head}{suffix}"


def _describe(kind: str, d: dict, stats: str = "") -> str:
    if kind == "roles":
        return _role_variant(d, stats, level="full")
    if kind == "traits":
        # 备注解释羁绊里的专有名词(【连击地格】【连击率】等):原来没发,模型不知道连击地格的效果只给站在上面的角色(2026-11-20)
        layers = ";".join(f"{l['count']}人:{l['desc']}" for l in d.get("layers", []))
        notes = " ".join(d.get("remarks") or [])
        return f"{d['type']}羁绊。{d.get('desc', '')} {layers} {notes}".strip()
    if kind == "equipment":
        # 基础属性的数值只在 properties 里:原来没发,简易装备只剩「简易装备。」,进阶装备只说「大幅度提高前台强度」
        stats = "、".join(f"{p['name']}+{p['value']}" for p in d.get("properties") or [] if p.get("name"))
        recipe = "、".join(f"{r['a_name']}+{r['b_name']}" for r in d.get("recipes", []))
        return (f"{d['category']}。" + (f"基础属性:{stats}。" if stats else "") + d.get("desc", "")
                + (f"(配方:{recipe})" if recipe else ""))
    if kind == "augments":
        return f"{d['quality_name']}投资策略。{d['desc']}"
    if kind == "companions":
        parts = [p for p in [d.get("desc") or "", ";".join(d.get("flow_effects") or [])] if p]
        body = ";".join(parts)
        return f"本局具体效果以详情页读到的为准。其他局可能出现的效果:{body}" if body else "本局具体效果以详情页读到的为准。"
    return d.get("desc", "")


@dataclass
class _RoleTally:
    final: int = 0          # 最终阵容里有这个角色的攻略篇数
    carry: int = 0          # 其中当主 C 的
    front: int = 0
    back: int = 0
    early: int = 0          # 前中期阵容里有这个角色的篇数
    supports: Counter = field(default_factory=Counter)   # 当主 C 时,同一篇最终阵容里的辅助(非主 C)
    carries: Counter = field(default_factory=Counter)    # 当辅助时,同一篇最终阵容里的主 C


def role_stats(con, pool: GuidePool | None = None) -> dict[str, str]:
    """每个角色在攻略池里的统计,写进角色的条目说明,随场上、备战席、商店的角色一起发给模型
    (维护者 2026-11-19:不查攻略时模型不知道角色该上前台还是后台、哪些角色强,强力角色常在备战席吃灰;
    强度按攻略统计,不光看主 C,还要看主 C 搭配的辅助)。

    只算攻略池里的(人挑过的);不再给按使用次数算的热度占比和排名:官方使用次数被低难占位的攻略垄断
    (2026-12-11 改)。搭配按篇数数。"""
    try:
        cards = pool_cards(con, pool)
    except sqlite3.Error:
        return {}
    tally: dict[str, _RoleTally] = {}
    for g in cards:
        board = g.get("final_board") or {}
        members = [(side, r.get("name") if isinstance(r, dict) else r, r) for side in ("front", "back")
                   for r in board.get(side) or []]
        members = [(side, n, r) for side, n, r in members if n]
        carries = set(g.get("carries") or []) | {n for _, n, r in members if isinstance(r, dict) and r.get("carry")}
        for side, name, _ in members:
            t = tally.setdefault(name, _RoleTally())
            t.final += 1
            setattr(t, side, getattr(t, side) + 1)
            if name in carries:
                t.carry += 1
                for _, other, _ in members:
                    if other not in carries:
                        t.supports[other] += 1
            else:
                for c in carries:
                    if c != name:
                        t.carries[c] += 1
        boards = g.get("example_boards") or {}
        early = {r.get("name") if isinstance(r, dict) else r for stage in ("early", "middle")
                 for side in ("front", "back") for r in (boards.get(stage) or {}).get(side) or []}
        for name in early - {None, ""}:
            tally.setdefault(name, _RoleTally()).early += 1
    out = {}
    for name, t in tally.items():
        parts = []
        if t.final:
            parts.append(f"终阵{t.final}篇({t.carry}主C)")
            if t.front and t.back:
                parts.append(f"前{t.front}/后{t.back}")
            elif t.front:
                parts.append("全前台")
            elif t.back:
                parts.append("全后台")
        if t.early:
            parts.append(f"前中{t.early}篇" + ("(仅过渡)" if not t.final else ""))
        # 只在这种身份够常见时列搭配:风堇 110 篇里只有 6 篇当主 C,列「当主 C 时配谁」会让模型以为它是主 C
        if t.supports and t.carry >= max(2, t.final / 4):
            parts.append("主C配" + "/".join(n for n, _ in t.supports.most_common(PARTNERS)))
        if t.carries and t.final - t.carry >= max(2, t.final / 4):
            parts.append("辅助配" + "/".join(n for n, _ in t.carries.most_common(PARTNERS)))
        out[name] = "攻略:" + ",".join(parts) if parts else ""
    return out


class NameIndex:
    def __init__(self, db_path: Path, guide_stats: bool = True, pool: GuidePool | None = None):
        """guide_stats:角色说明里带攻略统计(关掉攻略 use_guides 时不带,对比实验不漏攻略信息)。"""
        self.by_name: dict[str, list[Entity]] = {}
        self._by_key: dict[str, list[Entity]] = {}
        self._names: list[str] = []
        self._ignore: list[str] = []  # 词条名等容易误命中短羁绊名的长词(如「能量逃逸」不能算提到「能量」羁绊)
        if not db_path.exists():
            return
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            stats = role_stats(con, pool) if guide_stats else {}
            for kind in LINK_KINDS:
                for name, data in con.execute(f"SELECT name, data FROM {kind}"):
                    d = json.loads(data)
                    min_tier = (min((int(l["count"]) for l in d.get("layers") or [] if l.get("count")), default=0)
                                if kind == "traits" else 0)
                    role_st = stats.get(name, "") if kind == "roles" else ""
                    variants = (
                        {lv: _role_variant(d, role_st, level=lv) for lv in ("brief", "front", "back", "full")}
                        if kind == "roles" else {}
                    )
                    ent = Entity(kind=kind, name=name,
                                 text=variants["full"] if variants else _describe(kind, d, role_st),
                                 links=tuple(t["name"] for t in d.get("traits") or []) if kind == "roles" else (),
                                 min_tier=min_tier, variants=variants)
                    if not any(e.kind == kind for e in self.by_name.get(name, [])):
                        self.by_name.setdefault(name, []).append(ent)
            try:
                affixes = [r[0] for r in con.execute("SELECT name FROM affixes") if r[0]]
                self._ignore = sorted({a.translate(_NAME_DOTS) for a in affixes if len(a) >= 3}, key=len, reverse=True)
            except sqlite3.Error:
                pass
        finally:
            con.close()
        # 间隔点只在匹配时统一,条目仍用知识库原名。
        for name, entries in self.by_name.items():
            self._by_key.setdefault(name.translate(_NAME_DOTS), []).extend(entries)
        # 长名字优先匹配,避免「特战资金」被「资金」之类的短名字抢先
        self._names = sorted(self._by_key, key=len, reverse=True)

    def link(self, texts: list[str], *, exclude_kinds: set[str] | None = None,
             only_kinds: set[str] | None = None) -> list[Entity]:
        """在一组界面文字里找出出现的条目(完全相同,或文字包含条目名且名字至少 2 个字)。"""
        found: dict[tuple[str, str], Entity] = {}
        for text in texts:
            hits = self.get(text)
            if not hits:
                text = text.translate(_NAME_DOTS)
                for name in self._names:
                    if len(name) >= 2 and name in text:
                        hits = self._by_key[name]
                        break
            for e in hits or []:
                if exclude_kinds and e.kind in exclude_kinds:
                    continue
                if only_kinds and e.kind not in only_kinds:
                    continue
                found.setdefault((e.kind, e.name), e)
        return list(found.values())

    def get(self, name: str, *, kind: str | None = None) -> list[Entity]:
        items = self.by_name.get(name) or self._by_key.get(name.translate(_NAME_DOTS), [])
        return [e for e in items if e.kind == kind] if kind is not None else items

    def mentions(self, text: str) -> list[Entity]:
        """一段自由文字(模型的笔记)里提到的所有条目;link 每段文字只认一个,这里全找出来。"""
        text = text.translate(_NAME_DOTS)
        for ignore in self._ignore:
            if ignore in text and ignore not in self._by_key:
                text = text.replace(ignore, " ")    # 先遮掉词条名(如「能量逃逸」),避免误命中「能量」羁绊
        found: dict[tuple[str, str], Entity] = {}
        for name in self._names:
            if len(name) >= 2 and name in text:
                for e in self._by_key[name]:
                    found.setdefault((e.kind, e.name), e)
                text = text.replace(name, " ")    # 长名字先占掉,「特战资金」不再算出「资金」
        return list(found.values())


def format_entity(entity: Entity, level: str = "full") -> str:
    body = entity.render(level) if hasattr(entity, "render") else entity.text
    return f"- [{KIND_NAMES[entity.kind]}] {entity.name}:{body}"


def format_entities(entities: list[Entity], limit: int = 40) -> str:
    lines = [format_entity(e) for e in entities[:limit]]
    return "\n".join(lines)

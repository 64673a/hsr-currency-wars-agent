"""局面要点:程序从画面读到的数字和格子算出来的事实(设计文档 6.3)。只给事实,不给建议。

2026-11-16 复盘发现模型要的这些事实都得自己从坐标列表里数:同名有几张、羁绊到了哪一档、前台站了几个、
多出来没有利息的金币。数错、没数是「钱不花、前台只站一人、全是 1 星」的原因之一。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..vision.equipment import HACK_MOD, family

INTEREST_STEP, INTEREST_CAP = 10, 5        # 每 10 金币 1 利息,最多 5(规则卡,游戏内「金币说明」)
EXP_PER_BUY = 4                            # 买一次经验 +4(规则卡;有的投资策略会改)
# 羁绊到这一档时,这一区最左边一格是地格(维护者 2026-11-20:连击 2 档起前台最左,4 档起后台最左再一块)。
# 画面上只是一圈发光边框,模型不知道是什么(2026-11-20 那局把知更鸟、花火放了上去)
TILES = {"连击": (("front", 2), ("back", 4))}


@dataclass
class RoleFacts:
    """角色 → 羁绊,羁绊 → 各档人数,星徽 → 羁绊。从知识库读一次。"""

    traits_of: dict[str, list[str]] = field(default_factory=dict)
    positions: dict[str, str] = field(default_factory=dict)    # 角色键 → 能站的位置(前台 / 后台 / 前后台)
    costs: dict[str, set[int]] = field(default_factory=dict)   # 角色键 → 费用(供补位候选显示几费)
    display: dict[str, str] = field(default_factory=dict)      # 角色键 → 展示名
    layers: dict[str, list[int]] = field(default_factory=dict)
    star_req: dict[str, int] = field(default_factory=dict)   # 只数这个星级及以上的人(千星商会:每上场 1 位 3 星激活 1 级)
    exact: set[str] = field(default_factory=set)              # 人数恰好等于某档才激活(少女乐队:恰好 1 或 4 人)
    emblems: dict[str, str] = field(default_factory=dict)     # 星徽 → 装上后加入的羁绊(条目说明「装备者加入【连击】羁绊」)
    simple_items: set[str] = field(default_factory=set)       # 简易装备名(供装备栏有简易装备时提醒合成)
    trait_vars: dict[str, dict[int, tuple[str, int]]] = field(default_factory=dict)  # 羁绊 → {档位人数: (变量名, 数值)}

    def tiers(self, trait: str, names) -> set[int]:
        """这些角色(同名只算一个)让某个羁绊凑到的各档;星徽加入的人、星级要求都不计。"""
        count = len({_key(n) for n in names if n and trait in self.traits_of.get(_key(n), [])})
        return {c for c in self.layers.get(trait, []) if count >= c}

    def candidates(self, trait: str, exclude: set[str]) -> list[tuple[str, int]]:
        """某羁绊里还没上场的角色及其最低费用,按费用升序排(供「下一档差 1 人」列可补位候选)。"""
        out = []
        for k, ts in self.traits_of.items():
            if trait not in ts or k in exclude:
                continue
            cs = self.costs.get(k)
            if cs:
                out.append((self.display.get(k, k), min(cs)))
        return sorted(out, key=lambda item: (item[1], item[0]))

    @classmethod
    def load(cls, db: Path) -> "RoleFacts":
        out = cls()
        if not db.exists():
            return out
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            for name, summary in con.execute("SELECT name, summary FROM roles"):
                info = json.loads(summary)
                k = _key(name)
                out.traits_of[k] = list(info.get("traits") or [])
                if info.get("position"):
                    out.positions[k] = info["position"]
                out.display[k] = name
                if info.get("cost"):
                    out.costs.setdefault(k, set()).add(int(info["cost"]))
            for name, data in con.execute("SELECT name, data FROM traits"):
                d = json.loads(data)
                counts = sorted({int(l["count"]) for l in d.get("layers") or [] if l.get("count")})
                if counts:
                    out.layers[name] = counts
                head = (d.get("desc") or "").split("\n")[0]
                m = re.search(r"每上场\s*1\s*位\s*(\d)\s*星", head)
                if m:
                    out.star_req[name] = int(m.group(1))
                if "恰好" in head:
                    out.exact.add(name)
                for layer in d.get("layers") or []:
                    cnt = int(layer.get("count") or 0)
                    ldesc = layer.get("desc") or ""
                    vm = re.search(r"(\d+)\s*点【?(身高|召唤力)】?", ldesc)
                    if cnt and vm:
                        out.trait_vars.setdefault(name, {})[cnt] = (vm.group(2), int(vm.group(1)))
            for name, data in con.execute("SELECT name, data FROM equipment"):
                d = json.loads(data)
                if d.get("category") == "简易装备":
                    out.simple_items.add(name)
                m = re.search(r"装备者加入【(.+?)】羁绊", d.get("desc") or "")
                if d.get("category") == "星徽" and m:
                    out.emblems[name] = m.group(1)
        except (sqlite3.Error, ValueError, KeyError):
            pass
        finally:
            con.close()
        return out


def _key(name: str) -> str:
    return re.sub(r"[·•・]", "·", name or "")


def _deployed(text: str | None) -> tuple[int, int] | None:
    m = re.fullmatch(r"(\d+)/(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def economy(gold: int | None, exp: str | None, *, free_refresh: int | None = None,
            free_refresh_stale: bool = False, final: bool = False) -> str:
    """利息、闲置金币、升级还差几次经验,以及剩余免费刷新次数(可跨节点保留)。final:最后一个节点,没有下个节点的利息。"""
    parts = []
    if gold is not None:
        if final:
            parts.append(f"金币 {gold}")
        else:
            parts.append(f"金币 {gold}:下个节点利息 {min(gold // INTEREST_STEP, INTEREST_CAP)}")
            if gold > INTEREST_STEP * INTEREST_CAP:
                parts.append(f"超过 {INTEREST_STEP * INTEREST_CAP} 的 {gold - INTEREST_STEP * INTEREST_CAP} 金币不产生利息")
            elif gold // INTEREST_STEP < INTEREST_CAP:
                parts.append(f"再攒 {INTEREST_STEP - gold % INTEREST_STEP} 金币利息 +1")
        m = re.fullmatch(r"(\d+)/(\d+)", exp or "")
        if m and int(m.group(2)) > int(m.group(1)):
            need = int(m.group(2)) - int(m.group(1))
            times = math.ceil(need / EXP_PER_BUY)
            parts.append(f"升下一级还差 {need} 经验(买 {times} 次,{times * EXP_PER_BUY} 金币)")
    if free_refresh is not None and free_refresh > 0:
        if free_refresh_stale:
            parts.append(f"免费刷新至少 {free_refresh} 次(上节点留存,商店收起)")
        else:
            parts.append(f"免费刷新 {free_refresh} 次")
    return ";".join(parts)


def wrong_zone(zone: str, position: str) -> bool:
    """前台角色站后台会没有任何效果、不行动、所有技能失效;后台角色可以站前台(能吃自身技能/遗器/光锥),不算站错。"""
    return zone == "back" and position == "前台"


def misplaced(board: list, facts: RoleFacts) -> list[str]:
    """场上站错位置的角色:前台角色站在后台(不行动、所有技能失效)。"""
    out = []
    for s in board:
        if s.zone != "back" or not s.name:
            continue
        pos = facts.positions.get(_key(s.name), "")
        if wrong_zone(s.zone, pos):
            out.append(f"后台 {s.index + 1} 号 {s.name}(前台角色站后台不行动、所有技能失效)")
    return out


def simple_worn(board: list, equipped: dict[str, list[str]] | None, facts: RoleFacts) -> list[str]:
    """场上或备战席上目前穿着简易装备的角色(供装备栏有简易装备时提醒合成)。"""
    if not equipped or not facts.simple_items:
        return []
    present = {_key(s.name) for s in board if s.name and not s.name.startswith("道具")}
    out = []
    for role, items in equipped.items():
        if present and _key(role) not in present:
            continue
        simples = [i for i in items if family(i) in facts.simple_items]
        if simples:
            out.append(f"{role}({'、'.join(simples)})")
    return out


def seats(board: list, deployed: str | None, front_slots: int = 4) -> str:
    """前台站了几个、上场名额用了多少。"""
    front = sum(1 for s in board if s.zone == "front" and not s.empty)
    back = sum(1 for s in board if s.zone == "back" and not s.empty)
    text = f"前台 {front}/{front_slots}、后台 {back}"
    d = _deployed(deployed)
    if d:
        text += f";上场 {d[0]}/{d[1]}" + (f",还空 {d[1] - d[0]} 个名额" if d[1] > d[0] else "")
    return text


def copies(board: list) -> tuple[Counter, list[str]]:
    """场上 + 备战席每个角色各星级有几张(只算认出名字的角色)。返回 (Counter[(名字, 星级)], 说明行)。"""
    count: Counter = Counter()
    for s in board:
        if s.name and not s.name.startswith("道具") and s.stars:
            count[(s.name, s.stars)] += 1
    lines = []
    for name in sorted({n for n, _ in count}):
        by_star = {st: count[(name, st)] for st in (1, 2, 3) if count[(name, st)]}
        text = "、".join(f"{st}星×{n}" for st, n in sorted(by_star.items()))
        if by_star.get(1) == 2:
            text += "(再 1 张 1 星升 2 星)"
        if by_star.get(2) == 2:
            text += "(再 1 张 2 星升 3 星)"
        lines.append(f"{name} {text}")
    return count, lines


def shop_upgrades(shop: list[tuple[int, str | None, int | None]], count: Counter, two_star: set[int]) -> list[str]:
    """商店里买了就能升星的格子。two_star:价格是费用 3 倍的二星卡所在的格子。"""
    out = []
    for slot, name, _ in shop:
        if not name:
            continue
        star = 2 if slot in two_star else 1
        if count[(name, star)] == 2:
            out.append(f"商店 {slot} 号 {name}:买了就升 {star + 1} 星")
    return out


def _granted(equipped: dict[str, list[str]] | None, facts: RoleFacts) -> dict[str, set[str]]:
    """角色 → 身上星徽带来的羁绊(只有程序记下的穿戴,即程序执行的 equip)。"""
    out: dict[str, set[str]] = {}
    for role, items in (equipped or {}).items():
        for item in items:
            trait = facts.emblems.get(family(item))
            if trait:
                out.setdefault(_key(role), set()).add(trait)
    return out


_SPOTLIGHT_ROLE = re.compile(r"→\s*([^\s:：,，。;；(（]+)")
_DOUBLE_COUNT = re.compile(r"羁绊提供\s*2\s*个计数|羁绊计数\s*\+\s*1")
_TRAIT_COUNT_MOD = re.compile(r"羁绊(?:计数|人数|提供\s*\d+\s*个计数)|视为额外.*羁绊|多提供.*羁绊")


def _trait_modifiers(facts_lines: list[str] | None, board: list,
                     facts: RoleFacts) -> tuple[Counter, dict[str, list[str]], list[str]]:
    """从整局已知事实里解析影响羁绊人数的光环/修正:
    - 结构明确且绑定场上角色的(如「命定主角 → 那刻夏:羁绊提供 2 个计数」)精确计入 bonus;
    - 其他提及羁绊计数修正、算不准的记入 uncertain,避免程序错误断言「还差 1 人」。"""
    bonus: Counter = Counter()
    via: dict[str, list[str]] = {}
    uncertain: list[str] = []
    if not facts_lines:
        return bonus, via, uncertain
    on_field = {_key(s.name): s.name for s in board if s.zone in ("front", "back") and s.name}
    for line in facts_lines:
        if not line:
            continue
        if _DOUBLE_COUNT.search(line):
            m = _SPOTLIGHT_ROLE.search(line)
            if m:
                rk = _key(m.group(1))
                if rk in on_field:
                    applied = False
                    for t in facts.traits_of.get(rk, []):
                        if facts.layers.get(t):
                            bonus[t] += 1
                            via.setdefault(t, []).append(f"光环:{on_field[rk]}+1")
                            applied = True
                    if applied:
                        continue
                else:
                    continue
        if _TRAIT_COUNT_MOD.search(line):
            label = re.split(r"[:：]", line, maxsplit=1)[0].strip()[:24]
            if label and label not in uncertain:
                uncertain.append(label)
    return bonus, via, uncertain


def _field_counts(board: list, facts: RoleFacts,
                  equipped: dict[str, list[str]] | None = None,
                  facts_lines: list[str] | None = None) -> tuple[Counter, Counter, dict[str, list[str]], list[str]]:
    """场上每个羁绊算数的人数(星级要求够的)、人头数,和靠星徽/光环加入的计数(羁绊 → 来源)。
    同名只算一次;星徽带来的羁绊和角色自带的重复时也只算一次。
    穿戴记录按角色名记,同名的卡有一张在场上就算(看不出星徽在场上那张还是备战席那张)。"""
    stars: dict[str, int] = {}
    names: dict[str, str] = {}
    for s in board:
        if s.zone in ("front", "back") and s.name:
            stars[_key(s.name)] = max(stars.get(_key(s.name), 0), s.stars or 0)
            names[_key(s.name)] = s.name
    granted = _granted(equipped, facts)
    count: Counter = Counter()
    heads: Counter = Counter()
    via: dict[str, list[str]] = {}
    for n, st in stars.items():
        own = facts.traits_of.get(n, [])
        for t in own + sorted(granted.get(n, set()) - set(own)):
            heads[t] += 1
            if st >= facts.star_req.get(t, 0):
                count[t] += 1
            if t not in own:
                via.setdefault(t, []).append(f"星徽:{names[n]}")
    bonus, bonus_via, uncertain = _trait_modifiers(facts_lines, board, facts)
    for t, add in bonus.items():
        count[t] += add
        heads[t] += add
        via.setdefault(t, []).extend(bonus_via.get(t, []))
    return count, heads, via, uncertain


def reached(board: list, facts: RoleFacts, trait: str, equipped: dict[str, list[str]] | None = None,
            facts_lines: list[str] | None = None) -> int:
    """场上某个羁绊凑到的最高档(没激活为 0),人数和羁绊那一行一样算(场上角色 + 程序记下的星徽 + 已知光环)。"""
    count, _, _, _ = _field_counts(board, facts, equipped, facts_lines)
    return max((n for n in facts.layers.get(trait, []) if count[trait] >= n), default=0)


def active_traits(board: list, facts: RoleFacts, equipped: dict[str, list[str]] | None = None,
                  facts_lines: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """场上已激活的羁绊 [{name, count, tier}](人数和局面要点那一行一样算,档位高的在前)和算不准的规则修正。"""
    count, _, _, uncertain = _field_counts(board, facts, equipped, facts_lines)
    out = []
    for t, c in count.items():
        tier = max((n for n in facts.layers.get(t, []) if (c == n if t in facts.exact else c >= n)), default=0)
        if tier:
            out.append({"name": t, "count": c, "tier": tier})
    return sorted(out, key=lambda r: (-r["tier"], -r["count"], r["name"])), uncertain


def tiles(board: list, facts: RoleFacts, equipped: dict[str, list[str]] | None = None,
          facts_lines: list[str] | None = None) -> list[str]:
    """地格在哪一格、现在站的是谁。档位和羁绊那一行一样算(场上角色 + 程序记下的星徽 + 已知光环)。"""
    count, _, _, _ = _field_counts(board, facts, equipped, facts_lines)
    out = []
    for trait, spots in TILES.items():
        for zone, need in spots:
            if count[trait] < need:
                continue
            here = next((s for s in board if s.zone == zone and s.index == 0 and not s.empty), None)
            where = f"{'前台' if zone == 'front' else '后台'} 1 号(最左)是【{trait}地格】"
            out.append(where + (f",站着 {here.name or '没认出的角色'}" if here else ",空着"))
    return out


def traits(board: list, facts: RoleFacts, equipped: dict[str, list[str]] | None = None,
           facts_lines: list[str] | None = None) -> list[str]:
    """场上(前台 + 后台)的羁绊:当前人数和档位,`*` 是已激活的档。同名只算一次。
    星徽和已知光环计数算入对应羁绊;若存在算不准的羁绊修正,只列基础人数并注明修正,不断言「下一档差 1 人」。"""
    count, heads, via, uncertain = _field_counts(board, facts, equipped, facts_lines)
    on_field = {_key(s.name) for s in board if s.zone in ("front", "back") and s.name}
    lines, near, far = [], [], 0
    for t, h in sorted(heads.items(), key=lambda kv: (-count[kv[0]], kv[0])):
        c = count[t]
        layers = facts.layers.get(t) or []
        on = (lambda l: c == l) if t in facts.exact else (lambda l: c >= l)
        if t not in facts.exact and not any(on(l) for l in layers):
            if not uncertain and layers and layers[0] - c == 1:
                near.append(f"{t}(要 {facts.star_req[t]} 星)" if t in facts.star_req else t)
            else:
                far += 1
            continue
        marks = ",".join(f"{l}*" if on(l) else str(l) for l in layers)
        if t in facts.star_req:
            text = f"{t} {facts.star_req[t]} 星 {c} 人(场上 {h} 人)"
        else:
            text = f"{t} {c} 人"
        if t in via:
            parts = via[t]
            if all(p.startswith("星徽:") for p in parts):
                text += f"(含星徽:{'、'.join(p.removeprefix('星徽:') for p in parts)})"
            else:
                text += f"(含{'、'.join(parts)})"
        text += f"(档位 {marks})" if marks else ""
        if t in facts.exact:
            text += ",人数恰好等于某档才激活"
        elif not uncertain:
            nxt = next((l for l in layers if l > c), None)
            if nxt:
                text += f",下一档差 {nxt - c} 人"
                if nxt - c == 1 and t not in facts.star_req:
                    cands = facts.candidates(t, on_field)
                    if cands:
                        shown = "、".join(f"{n} {cost}费" for n, cost in cands[:6])
                        text += f"(可补:{shown}{'等' if len(cands) > 6 else ''})"
        lines.append(text)
    if near:
        lines.append("再上 1 人就激活:" + "、".join(near))
    if far:
        lines.append(f"另有 {far} 个离激活差 2 人以上,没列")
    if uncertain:
        lines.append(f"另有未计入的规则修正({'、'.join(uncertain)}),实际档位以界面为准")
    return lines


def skill_variables(board: list, facts: RoleFacts, equipped: dict[str, list[str]] | None = None,
                    facts_lines: list[str] | None = None) -> list[str]:
    """技能公式引用的客观变量:按羁绊档位确定的变量(身高、召唤力)以及程序记录的已穿戴装备数量(只算穿在角色身上的)。"""
    out: list[str] = []
    count, _, _, _ = _field_counts(board, facts, equipped, facts_lines)
    for trait, by_tier in sorted(facts.trait_vars.items()):
        c = count[trait]
        active_tier = max((t for t in by_tier if c >= t), default=0)
        if active_tier:
            var_name, val = by_tier[active_tier]
            out.append(f"{var_name} {val}({trait} {active_tier} 档)")
    if equipped:
        present = {_key(s.name) for s in board if s.name and not s.name.startswith("道具")}
        worn = sum(
            1
            for role, items in equipped.items()
            if (not present or _key(role) in present)
            for it in items
            if it != HACK_MOD
        )
        if worn > 0:
            out.append(f"已穿戴装备 {worn} 件(程序记录,以截图为准)")
    return out


def render(*, board: list | None, hud, shop: list | None, two_star: set[int], facts: RoleFacts | None,
           front_slots: int = 4, trial: dict[str, bool] | None = None,
           equipped: dict[str, list[str]] | None = None, free_refresh: int | None = None,
           free_refresh_stale: bool = False, bag_simple: bool = False, final: bool = False,
           facts_lines: list[str] | None = None) -> str:
    """「局面要点」整块。各项读不出时省略。equipped:程序记下的穿戴(角色 → 装备),用来把星徽算进羁绊。
    final:本局最后一个节点(2026-12-07 那局 3-7 带着 54 金币和一个好运令牌打完了最终首领)。"""
    parts = []
    eco = economy(hud.gold, hud.exp, free_refresh=free_refresh, free_refresh_stale=free_refresh_stale, final=final)
    if final:
        parts.append("- 本局最后一个节点:这一场打完对局就结束,金币(含利息)、道具和备战席里的东西之后都用不上")
    if eco:
        parts.append("- 经济:" + eco)
    if board:
        parts.append("- 站位:" + seats(board, hud.deployed, front_slots))
        if facts is not None:
            wrong = misplaced(board, facts)
            if wrong:
                parts.append("- 站错位置:" + ";".join(wrong))
        count, lines = copies(board)
        if lines:
            parts.append("- 同名张数(场上 + 备战席):" + ";".join(lines))
        ups = shop_upgrades(shop or [], count, two_star)
        if ups:
            parts.append("- " + ";".join(ups))
        if facts is not None:
            tl = traits(board, facts, equipped, facts_lines=facts_lines)
            if tl:
                parts.append("- 羁绊(按场上角色、程序装上的星徽和已知光环算):" + ";".join(tl))
            spots = tiles(board, facts, equipped, facts_lines=facts_lines)
            if spots:
                parts.append("- 地格:" + ";".join(spots))
            svars = skill_variables(board, facts, equipped, facts_lines=facts_lines)
            if svars:
                parts.append("- 技能变量:" + ";".join(svars))
            if bag_simple:
                worn_simple = simple_worn(board, equipped, facts)
                if worn_simple:
                    parts.append("- 装备:已有简易装备的角色 " + "、".join(worn_simple)
                                 + " 再穿简易装备会合成进阶装备,件数不变")
        tried = sorted({s.name for s in board if s.name and (trial or {}).get(s.name)})
        if tried:
            parts.append("- 试用角色(这局在商店或补给卡面上标着「试用」,账号里没有、用的试用版):" + "、".join(tried))
    return ("## 局面要点(程序算的)\n" + "\n".join(parts)) if parts else ""


def at_ready(board: list | None, hud, front_slots: int = 4, deployed: str | None = None) -> str:
    """出战时的客观数字,战斗结束后跟在本局经历的战斗那一行后面(设计文档 6.3「战后」):前台人数、场上星级、
    剩余金币、上场名额。不下结论,输了以后模型自己对照。"""
    parts = []
    if board:
        field_ = [s for s in board if s.zone in ("front", "back") and not s.empty]
        front = sum(1 for s in field_ if s.zone == "front")
        stars = sum(1 for s in field_ if s.stars >= 2)
        parts.append(f"出战时前台 {front}/{front_slots},场上 {len(field_)} 人其中 2 星及以上 {stars} 个")
    if hud is not None and hud.gold is not None:
        idle = hud.gold - INTEREST_STEP * INTEREST_CAP
        parts.append(f"剩 {hud.gold} 金币" + (f"(其中 {idle} 不产生利息)" if idle > 0 else ""))
    d = _deployed(deployed or (hud.deployed if hud is not None else None))
    if d and d[1] > d[0]:
        parts.append(f"上场 {d[0]}/{d[1]},空 {d[1] - d[0]} 个名额")
    return ",".join(parts)

"""装备相关的知识:合成配方、类别,以及攻略里各角色常配的装备。

给模型的是参考信息,不是指令:合成什么、给谁由模型结合装备效果、当前阵容和攻略判断(维护者要求,
不完全依赖攻略推荐)。装备效果描述走实体链接(index.py),这里只给配方和攻略统计。
攻略统计(每个角色在攻略池最终阵容里配的装备)备战时随装备栏附上场上、备战席的角色,也能 lookup equipment 查。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from .. import paths
from ..vision.equipment import EquipmentReader, Item, family
from .pool import GuidePool, pool_cards


def load_extra(path: Path | None = None) -> list[dict]:
    """装备补充(knowledge/equipment.yaml):官方接口里没有、对局里会出现的装备(如金垃圾袋)。"""
    target = path or paths.extra_equipment_file()
    if not target.exists():
        return []
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or []
    return [e for e in data if isinstance(e, dict) and e.get("id") and e.get("name")]


class EquipmentBook:
    def __init__(self, db_path: Path, pool: GuidePool | None = None, extra: list[dict] | None = None):
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT id, name, summary FROM equipment").fetchall()
            self.names = {i: n for i, n, _ in rows}
            self.categories = {i: json.loads(s).get("category", "") for i, _, s in rows}
            # 装备补充:知识库还没重建(或别人的知识库)时也要认得出;官方有了同名的就不用补充的
            have = set(self.names.values())
            for e in load_extra() if extra is None else extra:
                if e["name"] not in have:
                    self.names[str(e["id"])] = e["name"]
                    self.categories[str(e["id"])] = e.get("category", "")
            self.recipes: dict[tuple[str, str], str] = {}
            for product, a, b, _ in con.execute("SELECT product_id, a_id, b_id, craft_id FROM recipes"):
                if a in self.names and b in self.names and product in self.names:
                    self.recipes[tuple(sorted((self.names[a], self.names[b])))] = self.names[product]
            self.by_name = {n: i for i, n in self.names.items() if not n.endswith("·特权")}
            self._advice = self._guide_stats(con, pool)
        finally:
            con.close()

    @staticmethod
    def _guide_stats(con, pool: GuidePool | None = None) -> dict[str, tuple[Counter, int, int]]:
        """每个角色在攻略池的最终阵容里配的装备、出现的攻略篇数、其中配了装备的篇数(按篇数数:原来按使用次数加权,
        被低难占位的攻略带偏,比如刃的装备,2026-12-11 改)。辅助常常只在少数几篇里配装备,要和出现篇数一起看。"""
        stats: dict[str, Counter] = defaultdict(Counter)
        guides: Counter = Counter()
        equipped: Counter = Counter()
        for g in pool_cards(con, pool):
            for side in ("front", "back"):
                for r in (g.get("final_board") or {}).get(side) or []:
                    if not isinstance(r, dict) or not r.get("name"):
                        continue
                    guides[r["name"]] += 1
                    gear = r.get("equipment") or []
                    equipped[r["name"]] += bool(gear)
                    for e in gear:
                        stats[r["name"]][e] += 1
        return {name: (c, guides[name], equipped[name]) for name, c in stats.items()}

    def reader(self, templates_dir: Path) -> EquipmentReader:
        return EquipmentReader(templates_dir, self.names, self.categories)

    def category(self, name: str) -> str:
        return self.categories.get(self.by_name.get(family(name), ""), "")

    def simple_names(self) -> set[str]:
        return {name for name, item_id in self.by_name.items() if self.categories.get(item_id) == "简易装备"}

    def recipe(self, name: str) -> list[tuple[str, str]]:
        """按成品名查组成材料。"""
        return sorted(pair for pair, product in self.recipes.items() if product == name)

    def merge(self, a: str, b: str) -> str | None:
        """两件简易装备在角色身上合成的进阶装备(角色身上已有一件简易装备,再装一件就会合成);不是两件简易装备返回 None。"""
        if self.category(a) != "简易装备" or self.category(b) != "简易装备":
            return None
        return self.recipes.get(tuple(sorted((a, b))))

    def combos(self, items: list[Item]) -> list[tuple[int, int, str]]:
        """装备栏里两两能合成的:(编号, 编号, 成品名),同样的组合只列一次。"""
        out, seen = [], set()
        known = [i for i in items if i.name and not i.aha]     # 阿哈装备只能交给阿哈,不在装备栏里合成
        for n, a in enumerate(known):
            for b in known[n + 1:]:
                pair = tuple(sorted((a.name, b.name)))
                product = self.recipes.get(pair)
                if product and pair not in seen:
                    seen.add(pair)
                    out.append((a.index, b.index, product))
        return out

    def advice(self, roles: list[str], top: int = 3) -> list[str]:
        """每个角色在攻略池最终阵容里配得最多的 top 件装备,装备后面是配这件的篇数。"""
        lines = []
        for role in dict.fromkeys(roles):
            if role in self._advice:
                counter, n, k = self._advice[role]
                picks = "、".join(f"{e} {c}" for e, c in counter.most_common(top))
                if picks:
                    lines.append(f"- {role}(终阵 {n} 篇,其中 {k} 篇配了装备):{picks}")
        return lines

    def with_boxes(self, items: list[Item], boxes: dict[int, tuple[str, list[str]]]) -> list[str]:
        """缺的那一件在备战席道具里有的配方:装备栏的一件 + 道具里选一件,或两个道具各选一件。"""
        out, seen = [], set()
        have = [(f"装备栏{i.index}号", i.name) for i in items if i.name and not i.aha]
        offers = [(f"备战席{k}号的{title}", o) for k, (title, opts) in sorted(boxes.items()) for o in opts
                  if not re.sub(r"[·•・]", "·", title).startswith("阿哈·")]     # 阿哈的箱子开出来的是阿哈装备
        for (wa, a), (wb, b) in [(x, y) for x in have for y in offers] + [
                (x, y) for n, x in enumerate(offers) for y in offers[n + 1:] if x[0] != y[0]]:
            product = self.recipes.get(tuple(sorted((a, b))))
            if product and (product, wa, wb) not in seen:
                seen.add((product, wa, wb))
                cat = self.category(product)
                out.append(f"{product}{f'({cat})' if cat else ''} = {a}({wa})+ {b}({wb})")
        return out

    def describe(self, items: list[Item], roles: list[str],
                 boxes: dict[int, tuple[str, list[str]]] | None = None) -> tuple[str, list[str]]:
        """给模型的装备信息,以及要附上效果描述的装备名。roles:附攻略常配装备的角色(关掉攻略时传空)。"""
        from ..vision.equipment import format_items

        lines = ["装备栏(右上角,编号从 1 开始,括号里是坐标):" + format_items(items, coords=True)]
        combos = self.combos(items)
        if combos:
            lines.append("现在能合成:" + ";".join(
                f"{a}号+{b}号 → {p}" + (f"({self.category(p)})" if self.category(p) else "") for a, b, p in combos))
        partial = self.with_boxes(items, boxes or {})
        if partial:
            lines.append("用备战席道具里的选项能凑成的(道具可以先留着,等别的渠道拿到其中一半再开箱选另一半):\n"
                         + "\n".join(f"- {x}" for x in partial[:12]))
        advice = self.advice(roles)
        if advice:       # 只给名字不附效果描述:每人 3 件全展开太长,在装备栏里的照常有描述
            lines.append("攻略池最终阵容里这些角色配得最多的装备(数字是配这件的篇数):\n" + "\n".join(advice))
        names = [i.name for i in items if i.name] + [p for _, _, p in combos] + [x.split("(")[0].split(" =")[0]
                                                                                for x in partial[:12]]
        return "\n".join(lines), names

"""攻略池:人挑过的官方阵容攻略,模型只看池里的(设计文档 3.4)。

官方接口按热度给的攻略鱼龙混杂(低难占位、刷星琼、新手引导),接口里也没有能区分高难质量的字段
(认证标记、达人沙盒、weight 都和质量无关,2026-12-11 核对过),所以由人挑:

- 公共精选表 knowledge/guides.yaml:维护者整理,随仓库发布;便携版同步知识库时从 GitHub 换成最新的;
- 本机勾选 data/guides.local.yaml:网页上勾的,优先于公共表。维护者用它暂存、再用 cwagent guides export
  写进公共表;玩家也可以自己挑。

每篇攻略的状态按顺序取:本机勾选 > 公共精选表 > 自动排除(黑名单作者、新手引导)> 未审。未审的不给模型。
池里本赛季能用的太少(新赛季 ID 全部过期、很久没人维护)时,再加上自动筛选的(兜底)。
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .. import paths

POOL, OUT, PENDING = "pool", "out", "pending"
PICKS = (POOL, OUT)
MIN_POOL = 8                 # 池里能用的少于这么多篇时加上自动筛选的
FAVOUR_MIN = 200             # 自动筛选:没有使用次数的要收藏 ≥ 200 且写了说明、投资策略和投资环境(2026-11-18 维护者定)
NEWBIE = "LineupLevelNewbeeGuide"
# 刷星琼、图鉴、羁绊链路这类不是为了通关的攻略:只标「建议排除」,由人决定
FARM = re.compile(r"星琼|星穹奖励|图鉴|成就|速刷|刷羁绊|电表倒转|链路|逃课|推荐A[1-7](?!\d)")

_LOCK = threading.RLock()

HEADER = """\
# 攻略池(设计文档 3.4):人挑过的官方阵容攻略,模型只看 pool 里的。
# 网页「知识库 → 攻略」勾选后用 cwagent guides export 写进来,也可以直接改这个文件。
# pool:入池;同一主 C 的排在一起,按顺序编号。note 是前提(练度、星徽、词条、刚需角色),会给模型看,只写客观条件。
# excluded:排除;note 是理由,只给审阅的人看。carry、title 方便人看,以 id 为准。
# trusted:这些作者的新攻略在待审里排在最前;blocked:这些作者的攻略自动排除。
"""


class GuidePoolError(ValueError):
    pass


@dataclass
class Pick:
    id: str
    carry: str = ""
    title: str = ""
    note: str = ""

    def row(self) -> dict[str, str]:
        d = {"id": self.id, "carry": self.carry, "title": self.title, "note": self.note}
        return {k: v for k, v in d.items() if v}


@dataclass
class PoolFile:
    trusted: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    pool: list[Pick] = field(default_factory=list)
    excluded: list[Pick] = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> PoolFile:
        try:
            raw = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise GuidePoolError(f"攻略池文件不是合法的 YAML:{e}") from None
        if not isinstance(raw, dict):
            raise GuidePoolError("攻略池文件应是一个映射(trusted、blocked、pool、excluded)")

        def names(key: str) -> list[str]:
            v = raw.get(key) or []
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise GuidePoolError(f"攻略池文件的 {key} 应是作者名列表")
            return v

        def picks(key: str) -> list[Pick]:
            v = raw.get(key) or []
            if not isinstance(v, list):
                raise GuidePoolError(f"攻略池文件的 {key} 应是列表")
            out = []
            for item in v:
                if not isinstance(item, dict) or not item.get("id"):
                    raise GuidePoolError(f"攻略池文件的 {key} 里有一项没有 id:{item!r}"[:200])
                out.append(Pick(str(item["id"]), str(item.get("carry") or ""), str(item.get("title") or ""),
                                str(item.get("note") or "")))
            return out

        pf = cls(names("trusted"), names("blocked"), picks("pool"), picks("excluded"))
        twice = {p.id for p in pf.pool} & {p.id for p in pf.excluded}
        if twice:
            raise GuidePoolError(f"这些攻略同时在 pool 和 excluded 里:{'、'.join(sorted(twice))}")
        return pf

    def dump(self) -> str:
        def line(d: Any) -> str:
            return yaml.safe_dump(d, allow_unicode=True, default_flow_style=True, sort_keys=False, width=10**6).strip()

        out = [HEADER.rstrip("\n"), f"trusted: {line(self.trusted)}", f"blocked: {line(self.blocked)}", "pool:"]
        out += [f"- {line(p.row())}" for p in self.pool]
        out.append("excluded:")
        out += [f"- {line(p.row())}" for p in self.excluded]
        return "\n".join(out) + "\n"

    def decision(self, gid: str) -> tuple[str, str] | None:
        for kind, items in ((POOL, self.pool), (OUT, self.excluded)):
            for p in items:
                if p.id == gid:
                    return kind, p.note
        return None


@dataclass
class Status:
    status: str            # pool / out / pending
    source: str = ""       # 本机 / 公共 / 自动;未审的为空
    note: str = ""         # 入池的是前提,排除的是理由


@dataclass
class Selection:
    cards: list[dict[str, Any]]          # 给模型的攻略,已排好序(编号按这个顺序)
    notes: dict[str, str]                # id -> 前提
    fallback: bool                       # 池里能用的太少,加上了自动筛选的


def board_key(card: dict[str, Any]) -> tuple[str, ...]:
    board = card.get("final_board") or {}
    return tuple(sorted(r.get("name", "") if isinstance(r, dict) else str(r)
                        for side in ("front", "back") for r in board.get(side) or []))


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _complete(card: dict[str, Any]) -> bool:
    return _int(card.get("use_count")) > 0 or (
        _int(card.get("favour")) >= FAVOUR_MIN and bool(card.get("description"))
        and bool(card.get("recommended_augments")) and bool(card.get("environments")))


class GuidePool:
    def __init__(self, public_path: Path | None = None, local_path: Path | None = None):
        self.public_path = public_path or paths.guide_pool_file()
        self.local_path = local_path or paths.guide_local_file()

    # ---- 读写文件

    def public(self) -> PoolFile:
        if not self.public_path.exists():
            return PoolFile()
        return PoolFile.parse(self.public_path.read_text(encoding="utf-8"))

    def local(self) -> dict[str, dict[str, str]]:
        """本机勾选:id -> {pick, note}。"""
        if not self.local_path.exists():
            return {}
        raw = yaml.safe_load(self.local_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise GuidePoolError(f"{self.local_path} 应是 id 到勾选结果的映射")
        return {str(k): {"pick": str(v.get("pick")), "note": str(v.get("note") or "")}
                for k, v in raw.items() if isinstance(v, dict) and v.get("pick") in PICKS}

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    def _write_local(self, local: dict[str, dict[str, str]]) -> None:
        if not local:
            self.local_path.unlink(missing_ok=True)
            return
        rows = {k: ({"pick": v["pick"], "note": v["note"]} if v.get("note") else {"pick": v["pick"]})
                for k, v in local.items()}
        self._write(self.local_path, yaml.safe_dump(rows, allow_unicode=True, sort_keys=False, width=10**6))

    def set_local(self, ids: list[str], pick: str | None, note: str | None = None) -> None:
        """本机勾选:pick 为 pool / out;None 表示撤掉本机的勾选,回到公共表的结果。note 为 None 时保留原来的。"""
        if pick is not None and pick not in PICKS:
            raise GuidePoolError(f"未知的勾选:{pick}")
        with _LOCK:
            local = self.local()
            public = self.public()
            for gid in ids:
                if pick is None:
                    local.pop(gid, None)
                    continue
                old = local.get(gid)
                pub = public.decision(gid)
                keep = old["note"] if old else (pub[1] if pub and pub[0] == pick else "")
                local[gid] = {"pick": pick, "note": keep if note is None else note.strip()}
                if pub == (pick, local[gid]["note"]):      # 和公共表一样就不必记在本机
                    local.pop(gid)
            self._write_local(local)

    def prune_local(self) -> list[str]:
        """删掉和公共表结果一样的本机勾选(导出并提交、或从 GitHub 同步过之后它们就多余了,留着会盖住公共表以后的修改)。"""
        with _LOCK:
            local = self.local()
            public = self.public()
            dup = [gid for gid, v in local.items() if public.decision(gid) == (v["pick"], v["note"])]
            for gid in dup:
                local.pop(gid)
            if dup:
                self._write_local(local)
            return dup

    def replace_public(self, text: str) -> dict[str, list[str]]:
        """用另一份公共表(GitHub 上的)整体替换本机的公共表,先校验,读不了就不换。返回入池、移出池的标题。"""
        try:
            new = PoolFile.parse(text)
        except GuidePoolError as e:
            raise GuidePoolError(f"攻略池的格式当前程序读不了,可能要先更新程序:{str(e)[:300]}") from None
        with _LOCK:
            old = {p.id for p in self.public().pool}
            ids = {p.id for p in new.pool}
            diff = {"added": [p.title or p.id for p in new.pool if p.id not in old],
                    "removed": [p.title or p.id for p in self.public().pool if p.id not in ids]}
            self._write(self.public_path, text)
        return diff

    def export(self, decisions: dict[str, dict[str, str]], info: dict[str, tuple[str, str]] | None = None) -> dict[str, list[str]]:
        """把这些勾选(id -> {pick, note})写进公共表:入池的放进 pool(已有的原地替换),排除的放进 excluded。
        info:id -> (主 C, 标题),写进文件方便人看;没有的沿用文件里原来的。返回入池、排除的标题。"""
        info = info or {}
        out: dict[str, list[str]] = {"pool": [], "out": []}
        with _LOCK:
            pf = self.public()
            for gid, d in decisions.items():
                if d.get("pick") not in PICKS:
                    continue
                old = next((p for p in pf.pool + pf.excluded if p.id == gid), None)
                carry, title = info.get(gid) or ((old.carry, old.title) if old else ("", ""))
                pick = Pick(gid, carry, title, d.get("note") or "")
                target, other = (pf.pool, pf.excluded) if d["pick"] == POOL else (pf.excluded, pf.pool)
                other[:] = [p for p in other if p.id != gid]
                i = next((i for i, p in enumerate(target) if p.id == gid), None)
                if i is None:
                    target.append(pick)
                else:
                    target[i] = pick
                out[d["pick"]].append(title or gid)
            self._write(self.public_path, pf.dump())
        return out

    # ---- 状态和挑选

    def wanted_ids(self) -> list[str]:
        """池里的攻略 id(公共表和本机勾选的):同步时不在热度榜里的逐篇按 id 拉。"""
        local = self.local()
        ids = [p.id for p in self.public().pool if local.get(p.id, {}).get("pick") != OUT]
        return ids + [gid for gid, v in local.items() if v["pick"] == POOL and gid not in ids]

    def statuses(self, cards: list[dict[str, Any]]) -> dict[str, Status]:
        public, local = self.public(), self.local()
        blocked = set(public.blocked)
        out = {}
        for c in cards:
            gid = c["id"]
            if gid in local:
                out[gid] = Status(local[gid]["pick"], "本机", local[gid]["note"])
            elif (d := public.decision(gid)) is not None:
                out[gid] = Status(d[0], "公共", d[1])
            elif c.get("author") in blocked:
                out[gid] = Status(OUT, "自动", "黑名单作者")
            elif c.get("level") == NEWBIE:
                out[gid] = Status(OUT, "自动", "新手引导")
            else:
                out[gid] = Status(PENDING)
        return out

    def suggestions(self, cards: list[dict[str, Any]], statuses: dict[str, Status] | None = None) -> dict[str, str]:
        """建议排除的理由(id -> 理由):刷奖励的、没人用又收藏少或信息不全的、最终阵容和更好的一篇相同的。
        给待审时参考,也是兜底时自动筛选的规则。已排除的不算。"""
        statuses = statuses or self.statuses(cards)
        trusted = set(self.public().trusted)
        ranked = sorted((c for c in cards if statuses[c["id"]].status != OUT), key=lambda c: (
            statuses[c["id"]].status != POOL, -_int(c.get("use_count")), -_int(c.get("favour")), -_int(c.get("likes"))))
        seen: dict[tuple[str, ...], str] = {}
        out = {}
        for c in ranked:
            key = board_key(c)
            if statuses[c["id"]].status == POOL:
                seen.setdefault(key, c.get("title", ""))
                continue
            if FARM.search(f"{c.get('title', '')} {c.get('description', '')}"):
                out[c["id"]] = "像刷奖励、图鉴的攻略"
            elif not _complete(c) and c.get("author") not in trusted:
                out[c["id"]] = "没人用,收藏少或信息不全"
            elif key in seen:
                out[c["id"]] = f"最终阵容和「{seen[key]}」一样"
            else:
                seen[key] = c.get("title", "")
        return out

    def select(self, cards: list[dict[str, Any]]) -> Selection:
        """给模型的攻略:池里的,同一主 C 的排在一起(按公共表的顺序,本机加的在后面);
        能用的少于 MIN_POOL 篇时,再加上自动筛选的(没排除、没有建议排除理由的,按使用次数)。"""
        statuses = self.statuses(cards)
        order = {p.id: i for i, p in enumerate(self.public().pool)}
        chosen = sorted((c for c in cards if statuses[c["id"]].status == POOL),
                        key=lambda c: (order.get(c["id"], len(order)), c.get("published", ""), c["id"]))
        groups: dict[str, list[dict[str, Any]]] = {}
        for c in chosen:
            groups.setdefault((c.get("carries") or [""])[0], []).append(c)
        chosen = [c for g in groups.values() for c in g]
        notes = {c["id"]: statuses[c["id"]].note for c in chosen if statuses[c["id"]].note}
        fallback = len(chosen) < MIN_POOL
        if fallback:
            hints = self.suggestions(cards, statuses)
            ids = {c["id"] for c in chosen}
            chosen += sorted((c for c in cards if c["id"] not in ids and statuses[c["id"]].status == PENDING
                              and c["id"] not in hints),
                             key=lambda c: (-_int(c.get("use_count")), -_int(c.get("favour")), c.get("title", "")))
        return Selection(chosen, notes, fallback)


    def review(self, cards: list[dict[str, Any]]) -> dict[str, Any]:
        """网页审阅用:每篇的状态、来处、前提或理由、建议排除的理由、是否信任作者、给模型的编号。
        排序:池里的按编号;待审的有建议排除理由的在后、信任作者在前,其余按近期收藏;排除的按收藏。"""
        statuses = self.statuses(cards)
        hints = self.suggestions(cards, statuses)
        picked = self.select(cards)
        codes = {c["id"]: f"G{i}" for i, c in enumerate(picked.cards, 1)}
        trusted = set(self.public().trusted)
        rows = []
        for c in cards:
            st = statuses[c["id"]]
            rows.append({
                "id": c["id"], "title": c.get("title", ""), "carries": c.get("carries") or [],
                "author": c.get("author", ""), "published": c.get("published", ""),
                "use_count": _int(c.get("use_count")), "favour": _int(c.get("favour")),
                "recent_favour": _int(c.get("recent_favour")), "likes": _int(c.get("likes")),
                "emblem": bool(c.get("emblem")), "sub_expired": bool(c.get("sub_expired")),
                "key_traits": [f"{t.get('count', '')}{t.get('name', '')}" for t in c.get("key_traits") or []
                               if isinstance(t, dict)],
                "status": st.status, "source": st.source, "note": st.note,
                "suggest": hints.get(c["id"], "") if st.status == PENDING else "",
                "trusted": c.get("author") in trusted, "code": codes.get(c["id"], "")})
        rank = {POOL: 0, PENDING: 1, OUT: 2}
        order = {gid: i for i, gid in enumerate(codes)}
        rows.sort(key=lambda r: (rank[r["status"]], order.get(r["id"], len(order)), bool(r["suggest"]), not r["trusted"],
                                 -(r["recent_favour"] if r["status"] == PENDING else r["favour"]), r["title"]))
        return {"items": rows, "fallback": picked.fallback, "min_pool": MIN_POOL}


def read_cards(con) -> list[dict[str, Any]]:
    """知识库里本赛季的攻略卡片(整个赛季过期的不算)。"""
    import json

    cards = []
    for i, (d,) in enumerate(con.execute("SELECT data FROM guides")):
        g = json.loads(d)
        if not g.get("expired"):
            g.setdefault("id", f"#{i}")
            cards.append(g)
    return cards


def pool_cards(con, pool: GuidePool | None = None) -> list[dict[str, Any]]:
    """给模型的攻略卡片(攻略统计、装备统计也只算这些)。"""
    return (pool or GuidePool()).select(read_cards(con)).cards


def sync_public(pool: GuidePool | None = None, *, transport=None) -> dict[str, Any]:
    """便携版:用 GitHub 主分支上的 knowledge/guides.yaml 替换本机的公共表(git 克隆的随 git pull 更新,不调用这里)。"""
    from .. import github

    pool = pool or GuidePool()
    text, url = github.fetch_file("knowledge/guides.yaml", transport=transport)
    diff = pool.replace_public(text)
    return {**diff, "pruned": pool.prune_local(), "source": url}

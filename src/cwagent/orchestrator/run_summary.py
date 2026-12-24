"""对局的结构化结果:最后一次出战的阵容(星级、装备)、激活的羁绊、挂的攻略、投资环境和策略、主角光环、奇遇伙伴、
怪物词条。写进 meta.json 的 `summary`(设计文档 9.1),给以后统计阵容和攻略的效果用;读不到的写 null 或空表,不猜。"""

from __future__ import annotations

from . import situation

ZONES = {"front": "前台", "back": "后台"}


def lineup(board: list, *, node: str | None, level: int | None, deployed: str | None, facts: situation.RoleFacts,
           equipped: dict[str, list[str]], trial: dict[str, bool], facts_lines: list[str], before_ready: bool) -> dict:
    """出战时的阵容和激活的羁绊。before_ready 为 False 时,点出战前那一眼没认出来,阵容是这一轮开头的。

    装备只有程序记下的穿戴(equip 执行成功的),按角色名记:同名的卡在场上有两张时记在星级高的那张上。"""
    field = [s for s in board if s.zone in ZONES and not s.empty]
    worn = {situation._key(role): list(items) for role, items in equipped.items()}
    owner: dict[str, object] = {}
    for s in sorted(field, key=lambda s: -(s.stars or 0)):
        if s.name:
            owner.setdefault(situation._key(s.name), s)
    out: dict = {"node": node, "level": level, "deployed": deployed, "before_ready": before_ready}
    for zone in ZONES:
        out[zone] = []
        for s in sorted((s for s in field if s.zone == zone), key=lambda s: s.index):
            key = situation._key(s.name or "")
            role = {"slot": s.index + 1, "name": s.name, "stars": None if s.stars_unsure else s.stars or None,
                    "equipment": worn.get(key, []) if owner.get(key) is s else []}
            if trial.get(s.name or ""):
                role["trial"] = True
            out[zone].append(role)
    out["traits"], unsure = situation.active_traits(board, facts, equipped, facts_lines)
    if unsure:
        out["traits_unsure"] = unsure      # 会改羁绊人数、程序算不准的规则修正:上面的档位可能偏低
    return out


def _role(r: dict) -> str:
    text = r.get("name") or "没认出的角色"
    if r.get("stars"):
        text += f" {r['stars']}星"
    if r.get("equipment"):
        text += "[" + "、".join(r["equipment"]) + "]"
    return text


def _guide(g: dict | None) -> str:
    if not g:
        return "没挂"
    return f"{g.get('code') or ''}「{g.get('title') or ''}」({'开局指定' if g.get('by') == 'user' else '模型挂的'})"


def render(summary: dict) -> list[str]:
    """报表里「最终阵容与本局条件」一节的各行。"""
    out = []
    team = summary.get("lineup")
    if team:
        when = f"{team.get('node') or '?'} 出战时" + (f",{team['level']} 级" if team.get("level") else "")
        for zone, label in ZONES.items():
            out.append(f"- {label}({when}):" + ("、".join(_role(r) for r in team.get(zone) or []) or "空"))
        traits = "、".join(f"{t['name']} {t['tier']} 档({t['count']} 人)" for t in team.get("traits") or [])
        out.append("- 激活的羁绊:" + (traits or "没有")
                   + (f";没算进去的修正:{'、'.join(team['traits_unsure'])}" if team.get("traits_unsure") else ""))
        if not team.get("before_ready", True):
            out.append("- 点出战前那一眼没认出阵容,上面是这一轮开头的")
    else:
        out.append("- 阵容:没有记到(没出战过)")
    out.append("- 攻略:" + _guide(summary.get("guide")))
    out.append("- 投资环境:" + (summary.get("environment") or "没读到"))
    for key, label in (("strategies", "投资策略"), ("spotlights", "主角光环")):
        rows = [f"{r.get('node') or '开局'} {r['name']}" + (f"→{r['role']}" if r.get("role") else "")
                for r in summary.get(key) or []]
        out.append(f"- {label}:" + ("、".join(rows) or "没读到"))
    out.append("- 奇遇伙伴:" + ("、".join(summary.get("companions") or []) or "没读到"))
    affixes = summary.get("affixes") or {}
    out.append("- 敌人词条:" + (";".join(f"位面 {p} {'、'.join(names)}" for p, names in sorted(affixes.items())) or "没读到"))
    if not summary.get("from_start"):
        out.append("- 这一局是中途接手的,接手前的选择和穿上的装备没有记录")
    return out

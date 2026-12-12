"""货币战争 S2 角色技能数值抽取与渲染(数据源和表关系见 docs/ROLE_SKILLS_SOURCE.md)。

- 从 DimbreathBot/TurnBasedGameData 的 7 张表抽取 S2 全部角色的前后台技能数值与升星属性加成,
  生成紧凑的 role_skills.json(由 CI 发布到 gamedata 分支,用户同步时下载到 data/role_skills.json)。
- 数值格式:先 round(v, 4) 去 float32 存储误差,再用真正的四舍五入(非 Python 银行家舍入)。
- 多星级合并:模板相同且原文不含 #a/#b 时合并成 a/b/c(支持 1~3 星和 1~4 星);否则按星级分行。
- 前台改写技能按试用基准等级(战技/终结技/欢愉技 Lv8、普攻 Lv5、不随等级变 Lv1),条目里标「试用基准」。
"""

from __future__ import annotations

import gzip
import json
import math
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .clean import clean

DEFAULT_REPO = "DimbreathBot/TurnBasedGameData"
DEFAULT_COMMIT = "957e082a26122ad5a9f41d7b7746a363c7fcef25"
REQUIRED_TABLES = (
    "ExcelOutput/GridFightRoleBasicInfo.json",
    "ExcelOutput/GridFightRoleStar.json",
    "ExcelOutput/GridFightFrontSkill.json",
    "ExcelOutput/GridFightBackBESkillConfig.json",
    "ExcelOutput/GridFightBackSkillExtraDesc.json",
    "ExcelOutput/GridFightRolePropertyConfig.json",
    "TextMap/TextMapCHS.json",
)
_PLACEHOLDER = re.compile(r"#(\d+)\[([^\]]+)\](%?)")
_SLASHED_PLACEHOLDER = re.compile(r"#\d+\[[^\]]+\]%?\s*/\s*#\d+\[[^\]]+\]%?")
_FALLBACK_PROPS = {"StanceBreakAddedRatio": "击破效率", "ExtraSummonPower": "召唤力"}
_PCT_PROPS = ("Ratio", "Rate")


def fmt_val(val: float, spec: str, pct: bool) -> str:
    """去掉 float32 存储误差后按真正四舍五入格式化(不用 Python 的银行家 round)。"""
    v = round(val * 100 if pct else val, 4)
    if spec == "i":
        s = str(math.floor(v + 0.5))
    elif spec.startswith("f"):
        k = int(spec[1:])
        scaled = math.floor(v * (10 ** k) + 0.5) / (10 ** k)
        s = f"{scaled:.{k}f}"
    else:
        s = f"{v:g}"
    return s + ("%" if pct else "")


def _fmt_stat_val(val: float, is_pct: bool) -> str:
    v = round(val * 100 if is_pct else val, 4)
    if abs(v - round(v)) < 1e-4:
        s = str(int(round(v)))
    else:
        s = f"{v:.1f}".rstrip("0").rstrip(".")
    return s + ("%" if is_pct else "")


def _param_values(param_list: list[Any] | None) -> list[float]:
    return [float(p["Value"]) if isinstance(p, dict) else float(p) for p in (param_list or [])]


def render_desc(text: str, param_list: list[Any] | None, prop_names: dict[str, str]) -> str:
    if not text:
        return ""
    vals = _param_values(param_list)

    def repl(m: re.Match[str]) -> str:
        idx = int(m.group(1)) - 1
        return fmt_val(vals[idx], m.group(2), m.group(3) == "%") if 0 <= idx < len(vals) else m.group(0)

    rendered = _PLACEHOLDER.sub(repl, text)
    return clean(rendered, prop_names)


def merge_star_descs(stars: list[int], templates: list[str], params_list: list[list[Any] | None],
                     prop_names: dict[str, str]) -> str:
    """把同一技能在各星级的描述合并:
    - 所有星级模板一致且不含 #a/#b 时,差异数字拼成 a/b/c;
    - 否则按星级分行,避免出现难以阅读的多重斜杠。"""
    if not templates:
        return ""
    if len(templates) == 1:
        return render_desc(templates[0], params_list[0], prop_names)
    if len(set(templates)) == 1 and not _SLASHED_PLACEHOLDER.search(re.sub(r"<[^>]+>", "", templates[0])):
        vals_by_star = [_param_values(p) for p in params_list]

        def repl(m: re.Match[str]) -> str:
            idx = int(m.group(1)) - 1
            outs = [fmt_val(vals[idx], m.group(2), m.group(3) == "%") if 0 <= idx < len(vals) else "?"
                    for vals in vals_by_star]
            uniq = list(dict.fromkeys(outs))
            return uniq[0] if len(uniq) == 1 else "/".join(outs)

        merged = _PLACEHOLDER.sub(repl, templates[0])
        return clean(merged, prop_names)
    # 模板不同或自带 #a/#b:按星级分行
    rendered = [render_desc(t, p, prop_names) for t, p in zip(templates, params_list)]
    if len(set(rendered)) == 1:
        return rendered[0]
    return "\n".join(f"{st}星:{txt}" for st, txt in zip(stars, rendered) if txt)


def _trial_front_record(levels: dict[int, dict[str, Any]]) -> tuple[dict[str, Any], int | None]:
    """前台改写技能按试用基准取等级:不随等级变取 Lv1;普攻类(最高 10 级)取 Lv5;战技/终结技/欢愉技(最高 15 级)取 Lv8。"""
    if len(levels) == 1:
        return next(iter(levels.values())), None
    max_lv = max(levels)
    if max_lv >= 12 and 8 in levels:
        return levels[8], 8
    if max_lv <= 10 and 5 in levels:
        return levels[5], 5
    pick = 8 if 8 in levels else (5 if 5 in levels else max_lv)
    return levels[pick], pick


def _star_stats(rows: list[dict[str, Any]], prop_names: dict[str, str]) -> str:
    """提取随星级变化的升星属性加成(如生命增幅、速度增幅)。"""
    by_prop: dict[str, list[float]] = {}
    order: list[str] = []
    for row in rows:
        seen = {}
        for mod in row.get("GeneralPropertyModifyList") or []:
            pt = mod.get("PropertyType")
            if not pt:
                continue
            val = (mod.get("Value") or {}).get("Value", 0.0) if isinstance(mod.get("Value"), dict) else (mod.get("Value") or 0.0)
            seen[pt] = float(val)
            if pt not in order:
                order.append(pt)
        for pt in order:
            by_prop.setdefault(pt, [])
        for pt in by_prop:
            if len(by_prop[pt]) < len(rows):
                pass
    # 按行严格对齐
    by_prop = {pt: [] for pt in order}
    for row in rows:
        seen = {}
        for mod in row.get("GeneralPropertyModifyList") or []:
            pt = mod.get("PropertyType")
            if pt:
                v = (mod.get("Value") or {}).get("Value", 0.0) if isinstance(mod.get("Value"), dict) else (mod.get("Value") or 0.0)
                seen[pt] = float(v)
        for pt in order:
            by_prop[pt].append(seen.get(pt, 0.0))

    parts = []
    for pt in order:
        vals = by_prop[pt]
        if len(set(round(v, 4) for v in vals)) <= 1:
            continue   # 各星级一样的固定基础属性不占篇幅
        is_pct = any(tag in pt for tag in _PCT_PROPS)
        name = prop_names.get(pt) or _FALLBACK_PROPS.get(pt) or pt
        nums = "/".join(_fmt_stat_val(v, is_pct) for v in vals)
        parts.append(f"{name}+{nums}")
    return "、".join(parts)


def extract_from_tables(
    basic: list[dict[str, Any]],
    stars: list[dict[str, Any]],
    front: list[dict[str, Any]],
    back: list[dict[str, Any]],
    extra: list[dict[str, Any]],
    props_raw: list[dict[str, Any]],
    textmap: dict[str, str],
    *,
    season_id: int = 2,
    source_repo: str = DEFAULT_REPO,
    source_commit: str = "",
    game_version: str = "",
    official_role_ids: set[str] | None = None,
) -> dict[str, Any]:
    """从 7 张原始表抽取指定赛季的角色技能数值 JSON,并做完整性校验。"""
    def tm(h: Any) -> str:
        return textmap.get(str(h["Hash"]), "") if isinstance(h, dict) and "Hash" in h else ""

    prop_names = {**_FALLBACK_PROPS}
    for p in props_raw:
        pt = p.get("PropertyType")
        name = tm(p.get("PropertyName"))
        if pt and name:
            prop_names[pt] = name

    s_roles = [r for r in basic if r.get("SeasonID") == season_id]
    stars_by_role: dict[int, list[dict[str, Any]]] = {}
    for row in stars:
        stars_by_role.setdefault(int(row["ID"]), []).append(row)
    back_by_id = {int(x["SkillID"]): x for x in back}
    extra_by_id = {int(x["SkillID"]): x for x in extra}
    front_by_id: dict[int, dict[int, dict[str, Any]]] = {}
    for x in front:
        front_by_id.setdefault(int(x["SkillID"]), {})[int(x.get("Level", 1))] = x

    errors: list[str] = []
    roles_out: dict[str, dict[str, Any]] = {}

    for b in sorted(s_roles, key=lambda r: int(r["ID"])):
        rid = int(b["ID"])
        rows = sorted(stars_by_role.get(rid) or [], key=lambda r: int(r["Star"]))
        if not rows:
            errors.append(f"角色 {rid} 缺少星级配置")
            continue
        star_nums = [int(r["Star"]) for r in rows]

        # ---- 后台技能(按位置跨星级合并)
        back_skills: list[dict[str, Any]] = []
        nb = max((len(r.get("BackShowSkillIDList") or []) for r in rows), default=0)
        for i in range(nb):
            per_stars: list[int] = []
            sks: list[dict[str, Any]] = []
            for r in rows:
                sids = r.get("BackShowSkillIDList") or []
                if i < len(sids):
                    sid = int(sids[i])
                    if sid not in back_by_id:
                        errors.append(f"角色 {rid} 缺少后台技能 {sid}")
                        continue
                    per_stars.append(int(r["Star"]))
                    sks.append(back_by_id[sid])
            if not sks:
                continue
            desc = merge_star_descs(per_stars, [tm(s.get("SkillDesc")) for s in sks],
                                    [s.get("ParamList") for s in sks], prop_names)
            exs = [(st, extra_by_id[int(s["SkillID"])]) for st, s in zip(per_stars, sks)
                   if int(s["SkillID"]) in extra_by_id and extra_by_id[int(s["SkillID"])].get("ConditionDesc")]
            cond = merge_star_descs([st for st, _ in exs], [tm(e.get("ConditionDesc")) for _, e in exs],
                                    [e.get("ParamList") for _, e in exs], prop_names) if exs else ""
            item: dict[str, Any] = {
                "type": tm(sks[0].get("SkillTypeDesc")),
                "name": tm(sks[0].get("SkillName")),
                "desc": desc,
            }
            if cond:
                item["cond"] = cond
            back_skills.append(item)

        # ---- 前台改写技能(按技能名跨星级合并,按试用基准等级取值)
        front_groups: list[tuple[str, list[tuple[int, dict[str, Any], int | None]]]] = []
        front_pos: dict[str, int] = {}
        for r in rows:
            st = int(r["Star"])
            for raw_sid in r.get("FrontShowSkillIDList") or []:
                sid = int(raw_sid)
                if sid not in front_by_id:
                    errors.append(f"角色 {rid} 缺少前台技能 {sid}")
                    continue
                rec, trial_lv = _trial_front_record(front_by_id[sid])
                name = tm(rec.get("SkillName"))
                key = f"{tm(rec.get('SkillTypeDesc'))}|{name}"
                if key not in front_pos:
                    front_pos[key] = len(front_groups)
                    front_groups.append((key, []))
                front_groups[front_pos[key]][1].append((st, rec, trial_lv))

        front_skills: list[dict[str, Any]] = []
        for _, entries in front_groups:
            # 去重同一星级重复引用,但保留按星级顺序
            dedup: list[tuple[int, dict[str, Any], int | None]] = []
            seen_sids: set[int] = set()
            for st, rec, tlv in entries:
                sid = int(rec["SkillID"])
                if sid in seen_sids:
                    continue
                seen_sids.add(sid)
                dedup.append((st, rec, tlv))
            desc = merge_star_descs([st for st, _, _ in dedup], [tm(rec.get("SkillDesc")) for _, rec, _ in dedup],
                                    [rec.get("ParamList") for _, rec, _ in dedup], prop_names)
            trial_lv = next((tlv for _, _, tlv in dedup if tlv is not None), None)
            item = {
                "type": tm(dedup[0][1].get("SkillTypeDesc")),
                "name": tm(dedup[0][1].get("SkillName")),
                "desc": desc,
            }
            if trial_lv is not None:
                item["trial_level"] = trial_lv
            front_skills.append(item)

        roles_out[str(rid)] = {
            "stars": star_nums,
            "star_stats": _star_stats(rows, prop_names),
            "front": front_skills,
            "back": back_skills,
        }

    if official_role_ids is not None:
        extracted_ids = set(roles_out)
        missing = sorted(official_role_ids - extracted_ids)
        extra_ids = sorted(extracted_ids - official_role_ids)
        if missing or extra_ids:
            errors.append(f"与官方 role_list 不一致:缺失 {missing},多余 {extra_ids}")

    if errors:
        raise ValueError("角色技能抽取校验失败:\n" + "\n".join(errors[:20]))

    return {
        "schema": 1,
        "season_id": season_id,
        "source_repo": source_repo,
        "source_commit": source_commit,
        "game_version": game_version,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "roles": roles_out,
    }


def extract_from_dir(source_dir: Path, **kwargs: Any) -> dict[str, Any]:
    """从本地目录读取 7 张表并抽取。"""
    def load(rel: str) -> Any:
        p = source_dir / rel
        if not p.exists():
            p = source_dir / Path(rel).name
        return json.loads(p.read_text(encoding="utf-8"))

    return extract_from_tables(
        load("ExcelOutput/GridFightRoleBasicInfo.json"),
        load("ExcelOutput/GridFightRoleStar.json"),
        load("ExcelOutput/GridFightFrontSkill.json"),
        load("ExcelOutput/GridFightBackBESkillConfig.json"),
        load("ExcelOutput/GridFightBackSkillExtraDesc.json"),
        load("ExcelOutput/GridFightRolePropertyConfig.json"),
        load("TextMap/TextMapCHS.json"),
        **kwargs,
    )


def fetch_and_extract(*, repo: str = DEFAULT_REPO, ref: str = "main",
                      official_role_ids: set[str] | None = None,
                      season_id: int = 2) -> dict[str, Any]:
    """直接从 GitHub 拉取 7 张原始表(gzip)并抽取。"""
    commit = ref
    msg = ""
    if len(ref) < 40:
        headers = {"User-Agent": "cwagent-gamedata", "Accept": "application/vnd.github+json"}
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/commits/{ref}", headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                info = json.loads(r.read().decode("utf-8"))
                commit = info.get("sha") or ref
                msg = (info.get("commit") or {}).get("message") or ""
        except Exception:
            commit = ref

    base = f"https://raw.githubusercontent.com/{repo}/{commit}/"

    def get(rel: str) -> Any:
        req = urllib.request.Request(base + rel, headers={"User-Agent": "cwagent-gamedata", "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))

    tables = [get(rel) for rel in REQUIRED_TABLES]
    return extract_from_tables(
        *tables, season_id=season_id, source_repo=repo, source_commit=commit,
        game_version=msg.splitlines()[0].strip() if msg else "",
        official_role_ids=official_role_ids,
    )


def _format_side(skills: list[dict[str, Any]], side: str) -> str:
    if not skills:
        return ""
    parts = []
    has_trial = any(s.get("trial_level") for s in skills)
    for s in skills:
        typ = s.get("type") or ""
        name = s.get("name") or ""
        cond = f"({s['cond']})" if s.get("cond") else ""
        head = f"{typ}「{name}」{cond}" if typ else f"「{name}」{cond}"
        parts.append(f"{head}:{s.get('desc') or ''}")
    label = f"{side}技能(试用基准)" if (side == "前台" and has_trial) else f"{side}技能"
    return f"{label}:" + ";".join(parts)


def format_role_skills(skill_numbers: dict[str, Any], *, side: str = "full", position: str = "") -> str:
    """把角色 skill_numbers 渲染成发给模型的紧凑数值段。
    side: 'front' | 'back' | 'full'。"""
    stars = skill_numbers.get("stars") or []
    star_tag = f"1~{max(stars)}星" if len(stars) > 1 else ""
    parts: list[str] = []
    if skill_numbers.get("star_stats"):
        parts.append(f"升星({star_tag}):{skill_numbers['star_stats']}" if star_tag else f"升星:{skill_numbers['star_stats']}")
    front_txt = _format_side(skill_numbers.get("front") or [], "前台")
    back_txt = _format_side(skill_numbers.get("back") or [], "后台")
    if side == "front":
        if front_txt:
            parts.append(front_txt)
        elif back_txt:
            parts.append(back_txt)
        if position == "前后台" and back_txt:
            parts.append("(前后台通用,后台技能可用 lookup role 查看)")
    elif side == "back":
        if back_txt:
            parts.append(back_txt)
        elif front_txt:
            parts.append(front_txt)
        if position == "前后台" and front_txt:
            parts.append("(前后台通用,前台技能可用 lookup role 查看)")
    else:
        if front_txt:
            parts.append(front_txt)
        if back_txt:
            parts.append(back_txt)
    return "。".join(p for p in parts if p)

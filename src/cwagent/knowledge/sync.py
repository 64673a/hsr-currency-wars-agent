"""知识同步:拉取官方数据 → 整理 → 写入 sqlite → 导出 YAML → 下载模板图标。"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import httpx
import yaml

from .. import paths
from . import db
from .build import Knowledge, build
from .equipment import load_extra
from .official_api import OfficialApi, OfficialApiError
from .pool import GuidePool

Progress = Callable[[str, str], None]  # (阶段, 说明)

# March7thAssistant(GPL-3.0)仓库里的角色头像:和货币战争的卡面是同一套立绘,还包括皮肤。
# 名字表是「文件名 -> 中文名」,皮肤写成「火花·甜梦电波」「流萤「春日手信」」。
M7A_RAW = "https://raw.githubusercontent.com/moesnow/March7thAssistant/main"
M7A_NAMES = M7A_RAW + "/assets/config/character_names.json"
M7A_AVATAR = M7A_RAW + "/assets/images/share/character/{}.png"
HARD_LINEUPS = 100   # 另拉标了适合高难的前这么多篇:高难新套路使用次数少,容易排不进热度前 300


@dataclass
class SyncResult:
    counts: dict[str, int]
    meta: dict[str, str]
    warnings: list[str]
    lineups_fetched: int
    templates: dict[str, int] = field(default_factory=dict)  # 类别 -> 新下载数
    template_errors: list[str] = field(default_factory=list)
    public: list[str] = field(default_factory=list)          # 便携版从 GitHub 同步公共记忆、攻略池的结果


def load_companions() -> list[dict]:
    """公共档案 + 本机遇到的奇遇伙伴。"""
    from .companions import CompanionBook

    return CompanionBook().all()


def load_affixes() -> list[dict]:
    """公共档案 + 本机读到的敌人词条。"""
    from .affixes import AffixBook

    return AffixBook().list()


def load_trait_notes() -> dict[str, dict]:
    """羁绊补充(knowledge/traits.yaml):官方接口的羁绊说明是简述版,缺的数值和说明在这里补。"""
    path = paths.trait_notes_file()
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_role_skills(path: Path | None = None) -> dict[str, dict]:
    """从本地缓存(data/role_skills.json)读取角色技能数值表;没有或损坏时返回空 dict。"""
    target = path or paths.role_skills_file()
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        roles = data.get("roles") if isinstance(data, dict) else None
        return roles if isinstance(roles, dict) else {}
    except (OSError, ValueError):
        return {}


def sync_role_skills(*, target: Path | None = None,
                     transport: httpx.BaseTransport | None = None) -> tuple[dict[str, dict], str | None]:
    """从仓库 gamedata 分支下载 CI 抽取的角色技能数值(role_skills.json),缓存到 data/。
    下载失败时沿用本地旧缓存,并返回提示字符串写进知识库警告。"""
    from .. import github

    dest = target or paths.role_skills_file()
    try:
        text, _ = github.fetch_file("role_skills.json", branch="gamedata", transport=transport)
        parsed = json.loads(text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("roles"), dict) or not parsed["roles"]:
            raise ValueError("role_skills.json 缺少有效的 roles 字段")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".json.part")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, dest)
        return parsed["roles"], None
    except (RuntimeError, ValueError, OSError) as e:
        detail = " | ".join(line.strip() for line in str(e).splitlines() if line.strip())[:240]
        cached = load_role_skills(dest)
        if cached:
            return cached, f"角色技能数值未更新(沿用上次缓存):{detail}"
        return {}, f"角色技能数值未下载(沿用官方简述):{detail}"


def refresh_local(db_path: Path | None = None) -> None:
    """把本机档案里的奇遇伙伴、敌人词条刷进知识库(不联网、不动别的表):对局中读到新的就调用,网页知识库马上能看到。
    原来只在 knowledge sync / rebuild 时才并进去(维护者 2026-11-17:对局里读到的伙伴和词条在知识库里看不到)。"""
    from .build import affix_entries, companion_entries

    path = db_path or paths.knowledge_db()
    db.replace_entries(path, "companions", companion_entries(load_companions()))
    db.replace_entries(path, "affixes", affix_entries(load_affixes()))


def export_yaml(knowledge: Knowledge, out_dir: Path) -> None:
    """每类条目导出一个 YAML 文件,便于人工查看和比较版本差异。"""
    tmp = out_dir.with_name(out_dir.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for kind, entries in knowledge.entries.items():
        items = [{k: v for k, v in e.data.items() if k not in ("icon", "big_icon")} for e in entries]
        (tmp / f"{kind}.yaml").write_text(yaml.safe_dump(items, allow_unicode=True, sort_keys=False, width=120),
                                          encoding="utf-8")
    (tmp / "meta.yaml").write_text(yaml.safe_dump({**knowledge.meta, "counts": knowledge.counts(),
                                                   "warnings": knowledge.warnings}, allow_unicode=True),
                                   encoding="utf-8")
    shutil.rmtree(out_dir, ignore_errors=True)
    os.replace(tmp, out_dir)


def download_templates(icons: dict[str, dict[str, str]], out_dir: Path, *, workers: int = 4,
                       progress: Progress | None = None,
                       http: httpx.Client | None = None) -> tuple[dict[str, int], list[str]]:
    """下载模板图标到 <out_dir>/<类别>/<id>.<扩展名>,已存在的跳过。返回各类新下载数和错误列表。"""
    jobs = []
    for kind, mapping in icons.items():
        (out_dir / kind).mkdir(parents=True, exist_ok=True)
        for key, url in mapping.items():
            ext = Path(urlparse(url).path).suffix or ".png"
            target = out_dir / kind / f"{key}{ext}"
            if not (target.exists() and target.stat().st_size > 0):
                jobs.append((kind, url, target))
    downloaded: dict[str, int] = {k: 0 for k in icons}
    errors: list[str] = []
    if not jobs:
        return downloaded, errors
    own = http is None
    client = http or httpx.Client(timeout=30.0, follow_redirects=True)

    def fetch(job):
        kind, url, target = job
        resp = client.get(url)
        resp.raise_for_status()
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(resp.content)
        os.replace(tmp, target)
        return kind

    try:
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(fetch, job): job for job in jobs}
            for i, fut in enumerate(cf.as_completed(futures), 1):
                kind, url, _ = futures[fut]
                try:
                    downloaded[fut.result()] += 1
                except Exception as e:  # noqa: BLE001 - 单个图标失败不影响整体
                    errors.append(f"{kind} {url}: {e}")
                if progress and (i % 50 == 0 or i == len(jobs)):
                    progress("templates", f"图标 {i}/{len(jobs)}")
    finally:
        if own:
            client.close()
    return downloaded, errors


def download_avatars(out_dir: Path, *, progress: Progress | None = None,
                     http: httpx.Client | None = None) -> tuple[int, list[str]]:
    """下载 M7A 的角色头像和名字表到 <out_dir>/avatars/。名字表每次都更新,头像已存在的跳过。"""
    own = http is None
    client = http or httpx.Client(timeout=30.0, follow_redirects=True)
    try:
        try:
            resp = client.get(M7A_NAMES)
            resp.raise_for_status()
            names = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            return 0, [f"avatars {M7A_NAMES}: {e}"]
        folder = out_dir / "avatars"
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / "names.json.part"
        tmp.write_text(json.dumps(names, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, folder / "names.json")
        done, errors = download_templates({"avatars": {k: M7A_AVATAR.format(k) for k in names}}, out_dir,
                                          progress=progress, http=client)
        return done["avatars"], errors
    finally:
        if own:
            client.close()


def rebuild(*, db_path: Path | None = None, export_dir: Path | None = None) -> SyncResult:
    """不联网,用库里存的上次接口原始响应(raw_snapshots)重新整理一遍知识库。改了整理逻辑(如攻略卡片多存了字段)
    之后用,不必再请求官方接口;奇遇伙伴、敌人词条、羁绊补充、装备补充照常从 YAML 读最新的。"""
    path = db_path or paths.knowledge_db()
    if not path.exists():
        raise FileNotFoundError(f"没有知识库:{path},先运行 cwagent knowledge sync")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        raw = {name: json.loads(text) for name, text in con.execute("SELECT name, json FROM raw_snapshots")}
    finally:
        con.close()
    if "config" not in raw or "lineups" not in raw:
        raise FileNotFoundError("知识库里没有上次同步的原始响应,先运行 cwagent knowledge sync")
    knowledge = build(raw["config"], raw["lineups"], load_companions(), load_affixes(),
                      load_trait_notes(), load_role_skills(), load_extra())
    db.write(path, knowledge, {"config": raw["config"], "lineups": raw["lineups"]})
    export_yaml(knowledge, export_dir or paths.export_dir())
    return SyncResult(counts=knowledge.counts(), meta=knowledge.meta, warnings=knowledge.warnings,
                      lineups_fetched=len(raw["lineups"]))


def sync_public(*, memories=None, pool: GuidePool | None = None,
                transport: httpx.BaseTransport | None = None) -> list[str]:
    """便携版:从 GitHub 主分支换上最新的公共记忆和攻略池(包里的停在打包那天)。git 克隆的随 git pull 更新,不调用。
    连不上 GitHub 不算同步失败,沿用本机现有的,结果里说明。"""
    from ..memory import MemoryError
    from ..memory.sync import sync as memory_sync
    from .pool import GuidePoolError
    from .pool import sync_public as pool_sync

    out = []
    try:
        r = memory_sync(memories, transport=transport)
        parts = [f"{name} {len(r[k])} 条" for k, name in (("added", "新增"), ("updated", "更新"), ("removed", "删除")) if r[k]]
        out.append("公共记忆:" + (",".join(parts) if parts else "已是最新"))
    except (MemoryError, RuntimeError) as e:
        out.append(f"公共记忆没有更新:{str(e)[:200]}")
    try:
        r = pool_sync(pool, transport=transport)
        parts = [f"{name} {len(r[k])} 篇" for k, name in (("added", "入池"), ("removed", "移出")) if r[k]]
        out.append("攻略池:" + (",".join(parts) if parts else "已是最新"))
    except (GuidePoolError, RuntimeError) as e:
        out.append(f"攻略池没有更新:{str(e)[:200]}")
    return out


def _old_lineups(path: Path) -> dict[str, dict]:
    """上次同步存下的阵容原始响应(id -> 阵容):攻略池里的这次拉不到(作者删了、接口出错)时沿用。"""
    if not path.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT json FROM raw_snapshots WHERE name = 'lineups'").fetchone()
        finally:
            con.close()
        return {str(x.get("id")): x for x in json.loads(row[0]) if isinstance(x, dict)} if row else {}
    except (sqlite3.Error, ValueError):
        return {}


def fetch_lineups(api: OfficialApi, *, max_lineups: int, pool: GuidePool, old: dict[str, dict],
                  report: Progress) -> tuple[list[dict], list[str]]:
    """热度前 max_lineups 篇,加标了适合高难的前 HARD_LINEUPS 篇,再加攻略池里还没拉到的(逐篇按 id)。"""
    out: dict[str, dict] = {}
    warnings = []

    def add(items: list[dict]) -> None:
        for x in items:
            out.setdefault(str(x.get("id", "")), x)

    report("lineups", "拉取官方阵容")
    add(api.lineups(max_count=max_lineups, on_page=lambda n: report("lineups", f"阵容 {n} 条")))
    if max_lineups > 0:
        add(api.lineups(max_count=HARD_LINEUPS, hard=True,
                        on_page=lambda n: report("lineups", f"阵容 {len(out) + n} 条(含高难)")))
    missing = [gid for gid in pool.wanted_ids() if gid not in out]
    lost = []
    for i, gid in enumerate(missing, 1):
        report("pool", f"攻略池 {i}/{len(missing)}")
        try:
            add([api.lineup(gid)])
        except OfficialApiError:
            if gid in old:
                add([old[gid]])
            lost.append(gid)
    if lost:
        warnings.append(f"攻略池里有 {len(lost)} 篇这次没拉到(可能被作者删了),"
                        f"{'沿用上次的' if all(g in out for g in lost) else '其中有的没有旧数据'}:{'、'.join(lost[:5])}")
    return list(out.values()), warnings


def sync(*, max_lineups: int = 300, interval: float = 1.0, templates: bool = True,
         progress: Progress | None = None, api: OfficialApi | None = None,
         db_path: Path | None = None, export_dir: Path | None = None,
         templates_dir: Path | None = None, pool: GuidePool | None = None,
         public: bool = True, memories=None, transport: httpx.BaseTransport | None = None,
         fetch_role_skills: bool | None = None, role_skills_path: Path | None = None) -> SyncResult:
    """public:便携版先从 GitHub 换上最新的公共记忆和攻略池(git 克隆的不换);transport 只用于这一步。"""
    report = progress or (lambda stage, msg: None)
    path = db_path or paths.knowledge_db()
    pool = pool or GuidePool()
    public_notes = []
    if public and not paths.is_git_checkout():
        report("public", "同步公共记忆和攻略池")
        public_notes = sync_public(memories=memories, pool=pool, transport=transport)
    own = api is None
    api = api or OfficialApi(interval=interval)
    try:
        report("config", "拉取静态配置")
        config = api.config()
        lineups, fetch_warnings = fetch_lineups(api, max_lineups=max_lineups, pool=pool, old=_old_lineups(path),
                                                report=report)
    finally:
        if own:
            api.close()

    want_skills = (api is None or own) if fetch_role_skills is None else fetch_role_skills
    if want_skills:
        report("role_skills", "下载角色技能数值")
        skills_map, skill_warn = sync_role_skills(target=role_skills_path, transport=transport)
        if skill_warn:
            fetch_warnings.append(skill_warn)
    else:
        skills_map = load_role_skills(role_skills_path)

    report("build", "整理数据")
    knowledge = build(config, lineups, load_companions(), load_affixes(), load_trait_notes(), skills_map,
                      load_extra())
    knowledge.warnings += fetch_warnings
    report("write", "写入知识库")
    db.write(path, knowledge, {"config": config, "lineups": lineups})
    export_yaml(knowledge, export_dir or paths.export_dir())

    result = SyncResult(counts=knowledge.counts(), meta=knowledge.meta, warnings=knowledge.warnings,
                        lineups_fetched=len(lineups), public=public_notes)
    if templates:
        report("templates", "下载模板图标")
        out = templates_dir or paths.templates_dir()
        result.templates, result.template_errors = download_templates(knowledge.icons, out, progress=report)
        report("templates", "下载 M7A 角色头像")
        result.templates["avatars"], errors = download_avatars(out, progress=report)
        result.template_errors += errors
    report("done", json.dumps(result.counts, ensure_ascii=False))
    return result

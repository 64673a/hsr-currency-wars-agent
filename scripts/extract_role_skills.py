"""从 DimbreathBot/TurnBasedGameData 抽取货币战争 S2 角色技能数值,输出紧凑 JSON。

用法:
  uv run python scripts/extract_role_skills.py --out data/role_skills.json
  uv run python scripts/extract_role_skills.py --source-dir /path/to/gamedata --out data/role_skills.json
  uv run python scripts/extract_role_skills.py --out data/role_skills.json --check-official
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cwagent.knowledge.official_api import OfficialApi
from cwagent.knowledge.role_skills import DEFAULT_REPO, extract_from_dir, fetch_and_extract


def _official_role_ids() -> set[str]:
    api = OfficialApi(interval=1.0)
    try:
        cfg = api.config()
    finally:
        api.close()
    return {str(r["id"]) for r in cfg.get("role_list") or []}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="抽取货币战争 S2 角色技能数值 JSON")
    ap.add_argument("--source-dir", type=Path, default=None, help="本地解包数据目录(含 7 张表);不填则从 GitHub 拉取")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="上游数据仓库")
    ap.add_argument("--ref", default="main", help="上游分支或 commit SHA")
    ap.add_argument("--season", type=int, default=2, help="赛季编号(默认 2)")
    ap.add_argument("--min-roles", type=int, default=60, help="最少应抽到的赛季角色数(CI 自检)")
    ap.add_argument("--check-official", action="store_true", help="校验 S2 角色 ID 与官方接口 role_list 100% 一一对应(需能连米游社)")
    ap.add_argument("--out", type=Path, required=True, help="输出 JSON 路径")
    args = ap.parse_args(argv)

    official_ids = _official_role_ids() if args.check_official else None
    if args.source_dir is not None:
        data = extract_from_dir(args.source_dir, season_id=args.season, source_repo=args.repo,
                                source_commit=args.ref, official_role_ids=official_ids)
    else:
        data = fetch_and_extract(repo=args.repo, ref=args.ref, season_id=args.season,
                                 official_role_ids=official_ids)
    if len(data["roles"]) < args.min_roles:
        raise ValueError(f"抽到的角色数过少:{len(data['roles'])} < {args.min_roles}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = args.out.stat().st_size / 1024
    print(f"已写出 {args.out}: {len(data['roles'])} 个角色, {size_kb:.1f} KB (commit={data.get('source_commit')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

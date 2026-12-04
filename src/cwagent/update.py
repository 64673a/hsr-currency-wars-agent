"""版本信息和检查更新:和 GitHub 上最新的正式发布比版本号,只告诉用户有没有新版本、去哪下载,不自动更新。"""

from __future__ import annotations

import subprocess

import httpx

from . import __version__, github, paths


def local_commit() -> str | None:
    """git 克隆时当前的提交(短);便携包没有。"""
    if not paths.is_git_checkout():
        return None
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=paths.root(), capture_output=True, text=True,
                           timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def info() -> dict:
    return {"version": __version__, "commit": local_commit(), "install": "git" if paths.is_git_checkout() else "package",
            "repo": github.repo_url()}


def check(current: str = __version__, *, transport: httpx.BaseTransport | None = None) -> dict:
    """state:newer 有新版本 / latest 已是最新 / ahead 本机比最新发布还新(开发中的代码)。连不上时抛 RuntimeError。"""
    release = github.latest_release(transport=transport)
    latest, mine = github.parse_version(release["tag"]), github.parse_version(current)
    if latest is None or mine is None:
        raise RuntimeError(f"认不出版本号:最新发布 {release['tag'] or '(空)'},本机 {current}")
    state = "newer" if latest > mine else "latest" if latest == mine else "ahead"
    package = next((a for a in release["assets"] if a["name"].endswith(".zip")), None)
    return {"state": state, "current": current, "latest": release["tag"].lstrip("v"), "url": release["url"],
            "published_at": release["published_at"], "notes": release["notes"],
            "size": package["size"] if package else None}

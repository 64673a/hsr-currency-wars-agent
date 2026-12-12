"""从项目的 GitHub 仓库取东西:仓库里的文件(公共记忆)和最新发布(检查更新)。

国内经常连不上 raw.githubusercontent.com,仓库文件按顺序再试 jsDelivr 的镜像(它缓存分支最多约 12 小时)。
仓库可以用环境变量 CWAGENT_REPO 换成 fork。
"""

from __future__ import annotations

import os
import re

import httpx

REPO = os.environ.get("CWAGENT_REPO", "64673a/hsr-currency-wars-agent")
BRANCH = "main"
TIMEOUT = 15


def repo_url() -> str:
    return f"https://github.com/{REPO}"


def file_urls(path: str, *, branch: str = BRANCH) -> list[str]:
    """仓库指定分支上一个文件的下载地址,按优先顺序(raw → jsDelivr 主站 → jsDelivr Fastly 镜像)。"""
    return [f"https://raw.githubusercontent.com/{REPO}/{branch}/{path}",
            f"https://cdn.jsdelivr.net/gh/{REPO}@{branch}/{path}",
            f"https://fastly.jsdelivr.net/gh/{REPO}@{branch}/{path}"]


def fetch_file(path: str, *, branch: str = BRANCH, transport: httpx.BaseTransport | None = None) -> tuple[str, str]:
    """下载仓库指定分支上的一个文本文件,返回 (内容, 实际用的地址)。所有地址都失败时抛 RuntimeError,带上每个地址的原因。"""
    errors = []
    with httpx.Client(transport=transport, follow_redirects=True, timeout=TIMEOUT) as client:
        for url in file_urls(path, branch=branch):
            try:
                r = client.get(url)
                r.raise_for_status()
                return r.text, url
            except httpx.HTTPError as e:
                errors.append(f"{url}:{type(e).__name__} {e}".rstrip())
    raise RuntimeError("连不上 GitHub:\n" + "\n".join(errors))


def latest_release(*, transport: httpx.BaseTransport | None = None) -> dict:
    """最新的正式发布(不含网页预构建包 web-latest 这类预发布):tag、发布时间、页面地址、说明和附件。"""
    url = f"https://api.github.com/repos/{REPO}/releases/latest"
    try:
        with httpx.Client(transport=transport, follow_redirects=True, timeout=TIMEOUT) as client:
            r = client.get(url, headers={"Accept": "application/vnd.github+json"})
            r.raise_for_status()
            data = r.json()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 403:
            raise RuntimeError("GitHub 限制了查询次数(每小时 60 次),稍后再试") from None
        raise RuntimeError(f"查询最新版本失败:HTTP {e.response.status_code}") from None
    except httpx.HTTPError as e:
        raise RuntimeError(f"连不上 GitHub:{type(e).__name__} {e}".rstrip()) from None
    return {"tag": data.get("tag_name", ""), "published_at": data.get("published_at", ""),
            "url": data.get("html_url", ""), "notes": data.get("body") or "",
            "assets": [{"name": a.get("name", ""), "size": a.get("size", 0), "url": a.get("browser_download_url", "")}
                       for a in data.get("assets") or []]}


def parse_version(text: str) -> tuple[int, ...] | None:
    """「v0.3.1」「0.3.1」→ (0, 3, 1);认不出返回 None。"""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", text.strip())
    return tuple(int(x) for x in m[1].split(".")) if m else None

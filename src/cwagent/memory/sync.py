"""同步公共记忆:用 GitHub 主分支上的 knowledge/memories.yaml 替换本机的公共记忆文件。

给便携版用户:便携包里的公共记忆停在打包那天,维护者之后整理的经验靠这里拿到。git 克隆的直接 git pull,
这里不动受版本管理的文件(改了以后 git pull 会因为本地有改动而失败)。本机记忆(data/memory.sqlite)不受影响,
同 id 的本机修改照旧优先;和新公共文件一样的本机副本顺手删掉。
"""

from __future__ import annotations

import httpx

from .. import github, paths
from .store import MemoryStore

PATH = "knowledge/memories.yaml"


class SyncUnavailable(RuntimeError):
    pass


def sync(store: MemoryStore | None = None, *, transport: httpx.BaseTransport | None = None) -> dict:
    """返回新增、更新、删除的条目标题,删掉的本机副本 id,以及下载地址。"""
    if paths.is_git_checkout():
        raise SyncUnavailable("这是 git 克隆的仓库,公共记忆随代码一起用 git pull 更新")
    store = store or MemoryStore()
    text, url = github.fetch_file(PATH, transport=transport)
    diff = store.replace_public(text)
    return {**diff, "pruned": store.prune_local(), "source": url}

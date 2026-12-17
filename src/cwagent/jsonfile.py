"""对局记录里 JSON 小文件的原子写和容错读:进程被结束时不留半截文件,读到坏文件不影响别的对局。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def write_atomic(path: Path, text: str, *, attempts: int = 20, gap: float = 0.05) -> None:
    """先写同目录的临时文件再替换。Windows 上网页正好在读时目标文件被占用,替换会失败,稍等重试;
    一直替换不了就直接写,宁可这一次不原子,也不丢对局的结束时间和结果。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for i in range(attempts):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i + 1 < attempts:
                time.sleep(gap)
    path.write_text(text, encoding="utf-8")
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


def read_dict(path: Path) -> dict[str, Any]:
    """读一个 JSON 对象;没有、读不了、内容不完整或不是对象都当作空的。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}

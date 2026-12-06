"""记忆的存放:公共记忆在 knowledge/memories.yaml(随仓库发布),本机学到的在 data/memory.sqlite(不入库)。
同一 id 两处都有时以本机为准。"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path

import yaml

from .. import paths
from .models import Memory, Status, now


class MemoryError(ValueError):
    pass


class MemoryStore:
    def __init__(self, public_path: Path | None = None, local_path: Path | None = None):
        self.public_path = public_path or paths.root() / "knowledge" / "memories.yaml"
        self.local_path = local_path or paths.data_dir() / "memory.sqlite"
        self._lock = threading.RLock()

    # ---- 读取

    def public(self) -> list[Memory]:
        if not self.public_path.exists():
            return []
        raw = yaml.safe_load(self.public_path.read_text(encoding="utf-8")) or []
        if not isinstance(raw, list):
            raise MemoryError(f"{self.public_path} 应是记忆条目的列表")
        return [Memory.model_validate(item) for item in raw]

    def _connect(self) -> sqlite3.Connection:
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.local_path)
        con.execute("CREATE TABLE IF NOT EXISTS memories (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        return con

    def local(self) -> list[Memory]:
        if not self.local_path.exists():
            return []
        with self._lock, self._connect() as con:
            rows = con.execute("SELECT data FROM memories").fetchall()
        return [Memory.model_validate_json(r[0]) for r in rows]

    def all(self) -> list[tuple[Memory, str]]:
        """全部记忆及其来处("公共" / "本机"),本机覆盖同 id 的公共记忆。"""
        merged: dict[str, tuple[Memory, str]] = {m.id: (m, "公共") for m in self.public()}
        for m in self.local():
            merged[m.id] = (m, "本机")
        return sorted(merged.values(), key=lambda x: x[0].created)

    def get(self, memory_id: str) -> Memory | None:
        return next((m for m, _ in self.all() if m.id == memory_id), None)

    # ---- 写入(都写到本机库)

    def save(self, memory: Memory) -> Memory:
        memory = memory.model_copy(update={"updated": now()})
        with self._lock, self._connect() as con:
            con.execute("INSERT OR REPLACE INTO memories (id, data) VALUES (?, ?)",
                        (memory.id, memory.model_dump_json()))
        return memory

    def add(self, memory: Memory) -> Memory:
        if self.get(memory.id) is not None:
            raise MemoryError(f"记忆 {memory.id} 已存在")
        return self.save(memory)

    def _require(self, memory_id: str) -> Memory:
        memory = self.get(memory_id)
        if memory is None:
            raise MemoryError(f"记忆 {memory_id} 不存在")
        return memory

    def set_status(self, memory_id: str, status: Status) -> Memory:
        return self.save(self._require(memory_id).model_copy(update={"status": status}))

    def vote(self, memory_id: str, *, helped: bool, evidence: str = "") -> Memory:
        memory = self._require(memory_id)
        stats = memory.stats.model_copy(update={"helped": memory.stats.helped + int(helped),
                                                "hurt": memory.stats.hurt + int(not helped)})
        ev = memory.evidence + ([evidence] if evidence and evidence not in memory.evidence else [])
        return self.save(memory.model_copy(update={"stats": stats, "evidence": ev}))

    def mark_injected(self, memory_ids: list[str]) -> None:
        for mid in memory_ids:
            memory = self.get(mid)
            if memory is not None:
                self.save(memory.model_copy(update={"stats": memory.stats.model_copy(
                    update={"injected": memory.stats.injected + 1})}))

    def delete_local(self, memory_id: str) -> bool:
        with self._lock, self._connect() as con:
            return con.execute("DELETE FROM memories WHERE id = ?", (memory_id,)).rowcount > 0

    def export(self, memory_id: str) -> Path:
        """把一条记忆写进公共文件(同 id 则替换),之后可以提交到仓库;本机这份随后删掉(内容已经在公共文件里)。"""
        self.write_public([self._require(memory_id)])
        self.delete_local(memory_id)
        return self.public_path

    def write_public(self, memories: list[Memory]) -> Path:
        """把这些记忆写进公共文件:同 id 的条目原地替换,新的接在末尾;其他条目连同注释、格式原样不动。
        注入次数、投票和时间戳不写进公共文件。"""
        with self._lock:
            text = self.public_path.read_text(encoding="utf-8") if self.public_path.exists() else ""
            for memory in memories:
                text = _splice(text, memory.id, dump_entry(memory))
            self._write_public_text(text)
        return self.public_path

    def replace_public(self, text: str) -> dict[str, list[str]]:
        """用另一份公共记忆文件(GitHub 上的)整体替换本机的公共文件。先全部校验,有一条不认识就整份不换。
        返回新增、更新、删除的条目标题。"""
        try:
            raw = yaml.safe_load(text) or []
            if not isinstance(raw, list):
                raise ValueError("应是记忆条目的列表")
            new = [Memory.model_validate(item) for item in raw]
        except ValueError as e:
            raise MemoryError(f"公共记忆的格式当前程序读不了,可能要先更新程序:{str(e)[:300]}") from None
        old = {m.id: m for m in self.public()}
        diff: dict[str, list[str]] = {"added": [], "updated": [], "removed": []}
        for m in new:
            if m.id not in old:
                diff["added"].append(m.title)
            elif _content(m) != _content(old[m.id]):
                diff["updated"].append(m.title)
        ids = {m.id for m in new}
        diff["removed"] = [m.title for m in old.values() if m.id not in ids]
        with self._lock:
            self._write_public_text(text)
        return diff

    def prune_local(self) -> list[str]:
        """删掉本机库里和公共文件内容一样的副本,返回删掉的 id。
        本机副本会盖住同 id 的公共记忆:导出并提交、或同步过 GitHub 之后它们就是多余的,留着的话公共文件以后再改也看不到。"""
        public = {m.id: _content(m) for m in self.public()}
        dup = [m.id for m in self.local() if public.get(m.id) == _content(m)]
        for memory_id in dup:
            self.delete_local(memory_id)
        return dup

    def _write_public_text(self, text: str) -> None:
        self.public_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.public_path.with_suffix(".yaml.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.public_path)


def _content(memory: Memory) -> dict:
    """比较两份记忆用的内容:不算时间戳和注入、投票的计数。"""
    return memory.model_dump(mode="json", exclude={"created", "updated", "stats"})


class _EntryDumper(yaml.SafeDumper):
    """按公共文件手写的样子输出:多行文字用 |-,短列表写成一行。"""


def _str(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


def _seq(dumper: yaml.SafeDumper, value: list) -> yaml.Node:
    flow = all(isinstance(x, (str, int)) and "\n" not in str(x) for x in value) and sum(len(str(x)) for x in value) <= 60
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=flow)


_EntryDumper.add_representer(str, _str)
_EntryDumper.add_representer(list, _seq)


def dump_entry(memory: Memory) -> str:
    """一条记忆在公共文件里的写法(以「- id:」开头,末尾换行)。"""
    data = memory.model_dump(mode="json", exclude_defaults=True, exclude={"stats", "created", "updated"})
    data = {"id": memory.id, **{k: v for k, v in data.items() if k != "id"}}
    return yaml.dump([data], Dumper=_EntryDumper, allow_unicode=True, sort_keys=False, width=10**9)


def _splice(text: str, memory_id: str, entry: str) -> str:
    """在公共文件的文本里把 id 为 memory_id 的条目换成 entry;没有就接在末尾。条目以行首的「- id:」分隔。"""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.startswith("- id:")]
    for n, i in enumerate(starts):
        if lines[i][len("- id:"):].strip().strip("'\"") == memory_id:
            end = starts[n + 1] if n + 1 < len(starts) else len(lines)
            tail = "\n" if n + 1 < len(starts) else ""
            return "".join(lines[:i]) + entry + tail + "".join(lines[end:])
    body = text.rstrip("\n")
    return (body + "\n\n" if body else "") + entry


def dumps(memory: Memory) -> str:
    return json.dumps(memory.model_dump(mode="json"), ensure_ascii=False, indent=2)

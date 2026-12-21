"""对局此刻在做什么:对局目录里的 current.json。

pending.json 只在问模型时存在,模型一答完就删;整步的操作全部执行完才写进 steps.jsonl;战斗最长几十分钟不写记录。
游戏内悬浮窗要知道的「现在是战斗中还是程序在处理、这一轮做到第几个操作、模型最新的笔记」,在这两个文件里都没有,
所以主循环另外写这个小文件:阶段变化、每个操作开始和结束时写一次。用文件而不是进程内的状态,
网页服务启动的对局和命令行启动的对局都能读到(和 pending.json 一样)。

内容:
- phase:rule(程序在处理界面)/ decide(问模型)/ act(执行这一轮的操作)/ battle(战斗中)/ pause(暂停,reason 写原因)
- since:进入这个阶段的时刻(time.time());step、screen、node:这一步的步号、界面、节点
- decision:最近一次执行的决策:step、model、episode、turn、analysis、alternatives、
  actions(每条 text 操作、reason 理由、state 状态、receipt 程序回执)。下一轮决策开始执行时才换掉
- notes、notes_step:模型当前的笔记(run_notes)和它是第几步写的
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from ..jsonfile import read_dict, write_atomic

PHASES = ("rule", "decide", "act", "battle", "pause")
STATES = ("pending", "running", "done", "failed", "skipped")   # 待运行、进行中、已完成、失败、没执行(前面停下了)


class Current:
    """写 current.json。path 为 None 时什么都不做(测试里的假 trace 没有对局目录)。"""

    def __init__(self, path: Path | None):
        self.path = path
        self.data: dict[str, Any] = {}
        self._lock = threading.Lock()

    def phase(self, phase: str, *, step: int | None = None, screen: str | None = None, node: str | None = None,
              reason: str | None = None) -> None:
        """进入一个阶段。阶段和这几项都没变时不重写(规则处理每一步都会调)。"""
        with self._lock:
            same = (self.data.get("phase") == phase and self.data.get("screen") == screen
                    and self.data.get("node") == node and self.data.get("reason") == reason)
            if same:
                return
            if self.data.get("phase") != phase:
                self.data["since"] = time.time()
            self.data.update(phase=phase, step=step, screen=screen, node=node, reason=reason)
            self._write()

    def notes(self, text: str, step: int | None) -> None:
        """模型改写了笔记;和现在的一样时不动(重复写同样的笔记不算更新)。"""
        text = (text or "").strip()
        with self._lock:
            if not text or text == self.data.get("notes"):
                return
            self.data.update(notes=text, notes_step=step)
            self._write()

    def act(self, step: int, decision: dict[str, Any], actions: list[tuple[str, str]]) -> "Progress":
        """开始执行一轮决策的操作。actions 是 (操作说明, 模型给的理由)。"""
        with self._lock:
            self.data["decision"] = {
                "step": step, "model": decision.get("model") or "", "episode": decision.get("episode"),
                "turn": decision.get("turn"), "analysis": decision.get("analysis") or "",
                "alternatives": list(decision.get("alternatives") or []),
                "actions": [{"text": t, "reason": r, "state": "pending", "receipt": ""} for t, r in actions],
            }
            if self.data.get("phase") != "act":
                self.data["since"] = time.time()
            self.data.update(phase="act", step=step, reason=None)
            self._write()
        return Progress(self)

    def _set(self, index: int, state: str, receipt: str | None = None) -> None:
        with self._lock:
            items = (self.data.get("decision") or {}).get("actions") or []
            if not 0 <= index < len(items):
                return
            items[index]["state"] = state
            if receipt is not None:
                items[index]["receipt"] = receipt
            self._write()

    def _skip_rest(self) -> None:
        with self._lock:
            items = (self.data.get("decision") or {}).get("actions") or []
            changed = False
            for item in items:
                if item["state"] in ("pending", "running"):
                    item["state"] = "skipped"
                    changed = True
            if changed:
                self._write()

    def _write(self) -> None:
        if self.path is None:
            return
        try:
            write_atomic(self.path, json.dumps(self.data, ensure_ascii=False), attempts=5)
        except OSError:
            pass   # 悬浮窗看的,写不进去不影响对局


class Progress:
    """一轮操作的执行进度:start(i) 开始第 i 个,end(i, 回执) 做完,skip_rest() 收尾时把没做的标成没执行。"""

    def __init__(self, current: Current):
        self._current = current

    def start(self, index: int) -> None:
        self._current._set(index, "running")

    def end(self, index: int, receipts: list[str] | str, *, failed: bool = False) -> None:
        text = receipts if isinstance(receipts, str) else ";".join(r for r in receipts if r)
        self._current._set(index, "failed" if failed else "done", text)

    def skip_rest(self) -> None:
        self._current._skip_rest()


def read(path: Path) -> dict[str, Any]:
    """悬浮窗读 current.json;没有或内容不完整都当作空的。"""
    return read_dict(path)

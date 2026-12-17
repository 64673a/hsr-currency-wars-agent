"""每一步程序时间花在哪:按阶段记次数、净用时和含子阶段的总用时(设计文档 9.1)。

阶段可以嵌套(备战的买卡里有截图、文字识别),净用时 self_s 扣掉了子阶段,各阶段的 self_s 可以相加;
含子阶段的 elapsed_s 会重复计算,不能相加。只记创建它的那个线程(主循环),别的线程里调用直接放过。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from functools import wraps

# 报表里显示的名字;没列出的按原样显示(备战操作是「act:<类型>」)
NAMES = {
    "settle": "等画面静止", "grab": "截图", "ocr": "文字识别", "shot": "存截图", "perceive": "读局面",
    "board": "认阵容", "items": "认道具栏", "marks": "画标号", "hints": "组装输入", "ready_prepare": "备战固定流程",
    "crystals": "开晶矿", "execute": "执行点击类操作", "sleep": "主动等待", "inspect": "点开读说明",
    "settlement": "读结算明细", "knowledge": "刷新知识",
}


class PhaseTiming:
    def __init__(self, clock=time.perf_counter):
        self._clock = clock
        self._owner = threading.get_ident()
        self._rows: dict[str, list] = {}          # 名字 → [次数, 净用时, 含子阶段用时]
        self._stack: list[list] = []              # [名字, 开始时刻, 子阶段累计]

    def _mine(self) -> bool:
        return threading.get_ident() == self._owner

    def begin(self, label: str) -> None:
        if self._mine():
            self._stack.append([label, self._clock(), 0.0])

    def end(self) -> None:
        if not self._mine() or not self._stack:
            return
        label, started, children = self._stack.pop()
        spent = self._clock() - started
        if self._stack:
            self._stack[-1][2] += spent
        row = self._rows.setdefault(label, [0, 0.0, 0.0])
        row[0] += 1
        row[1] += max(0.0, spent - children)
        row[2] += spent

    @contextmanager
    def during(self, label: str):
        self.begin(label)
        try:
            yield
        finally:
            self.end()

    def clear(self) -> None:
        """每一步开始时清空;没收尾的阶段(异常跳出)一并丢掉。"""
        self._rows.clear()
        self._stack.clear()

    def snapshot(self) -> dict[str, dict]:
        return {k: {"count": n, "self_s": round(own, 3), "elapsed_s": round(total, 3)}
                for k, (n, own, total) in self._rows.items()}


def measured(label: str):
    """方法装饰器:对象有 phases 属性(PhaseTiming)时把这次调用记成一个阶段。"""
    def wrap(method):
        @wraps(method)
        def run(self, *args, **kwargs):
            phases = getattr(self, "phases", None)
            if phases is None:
                return method(self, *args, **kwargs)
            with phases.during(label):
                return method(self, *args, **kwargs)
        return run
    return wrap

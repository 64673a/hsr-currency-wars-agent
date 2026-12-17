"""停止对局:立即停止,或预约在出战前、本场结算后、本面首领结算后停(设计文档 7.1)。

它本身就是停止信号(threading.Event):立即停止、预约到点都 set(),原来只认 Event 的地方照旧生效。
预约只在两个边界检查:点「出战」之前(prepare),节点结算页点「继续挑战」之前(battle;本面首领那场也算 plane)。
"""

from __future__ import annotations

import threading

MODES = ("now", "prepare", "battle", "plane", "cancel")
LABELS = {"prepare": "出战前", "battle": "本场结算后", "plane": "本面首领结算后"}


class StopPlan(threading.Event):
    def __init__(self):
        super().__init__()
        self._guard = threading.Lock()
        self.mode: str | None = None       # 预约的时机(LABELS 的键),没有预约为 None
        self.reached: str | None = None    # 按预约停下时是哪个时机
        self.plane: str | None = None      # 预约「本面首领结算后」时所在的位面(主循环填)

    def schedule(self, mode: str) -> None:
        """now 立即停止;prepare / battle / plane 预约;cancel 取消还没到点的预约。已经停了就不能再改。"""
        if mode not in MODES:
            raise ValueError(f"停止时机只能是 {' / '.join(MODES)}")
        with self._guard:
            if mode == "now":
                self.set()
                return
            if self.is_set():
                raise ValueError("对局已经在停止了")
            self.mode = None if mode == "cancel" else mode
            self.plane = None

    def reach(self, boundary: str, *, boss: bool = False) -> bool:
        """主循环到了某个边界时问一声:预约的就是这里(本面首领那场的结算也满足「本场结算后」以外的 plane)就停。"""
        with self._guard:
            if self.is_set() or not self.mode:
                return False
            if boundary == self.mode or (boundary == "battle" and boss and self.mode == "plane"):
                self.reached = self.mode
                self.set()
                return True
            return False

    def reach_plane(self, plane: str | None) -> bool:
        """位面号变了还没在首领结算页停下(没认出哪场是首领):进了下一个位面就停,不在新位面做任何操作。"""
        with self._guard:
            if self.is_set() or self.mode != "plane" or not plane:
                return False
            if self.plane is None:
                self.plane = plane
                return False
            if plane != self.plane:
                self.reached = "plane"
                self.set()
                return True
            return False

    def describe(self) -> str | None:
        """给网页和 agent 看的一句:预约了什么,或按预约停在了哪里。"""
        if self.reached:
            return f"按预约在{LABELS[self.reached]}停止"
        if self.mode and not self.is_set():
            return f"已预约{LABELS[self.mode]}停止"
        return None

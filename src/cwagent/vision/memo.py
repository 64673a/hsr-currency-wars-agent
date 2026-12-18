"""模板比对的两个提速手段:按像素记住结果,以及把互不相关的格子分给几个线程同时比。

认阵容、认装备栏都是「这块像素和几十上百张模板逐一比」,结果只取决于像素和模板库。备战里相邻两步大多数格子
一个像素都没变,照样从头比一遍;一张卡和上百张模板也是一张接一张比。OpenCV 比对时会放开 GIL,分给几个线程
就能同时用上几个核。两种做法都不改变结果:像素完全一样才算记住过,各次比对互不依赖、汇总仍按原来的顺序。

按模板分线程,不按格子分:认不出头像、要退回比官方图标和商店立绘的卡,一张要比别的卡慢十倍(2026-12-18
Windows 实测约 0.35 秒),按格子分时一帧的用时被最慢的那张卡卡住。
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

import numpy as np

T = TypeVar("T")
R = TypeVar("R")

_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()
_IN_POOL = threading.local()   # 线程池里的线程都标上


def workers() -> int:
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def pmap(fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
    """按顺序返回 fn(每一项);两项以上时分给共用的线程池同时算(异常照样抛出)。
    已经在线程池里(外层按格子分了线程,里层又想按模板分)时顺序算,免得线程互相等着死锁。"""
    items = list(items)
    if len(items) < 2 or workers() < 2 or getattr(_IN_POOL, "on", False):
        return [fn(x) for x in items]
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=workers(), thread_name_prefix="match", initializer=_mark_pool)
    return list(_POOL.map(fn, items))


def pmap_each(fn: Callable[[T], R], items: Iterable[T]) -> list[R]:
    """按顺序返回 fn(每一项),适合很多项、每项不到几毫秒的活(一张卡和上百张模板逐一比):分成线程数两倍的段,
    隔项交错分配(相邻的模板开销常常相近,交错后各段的量更均衡),免得每项都排一次队。"""
    items = list(items)
    n = min(len(items), workers() * 2)
    if n < 2:
        return [fn(x) for x in items]
    done = pmap(lambda part: [fn(x) for x in part], [items[i::n] for i in range(n)])
    out: list = [None] * len(items)
    for i, part in enumerate(done):
        out[i::n] = part
    return out


def _mark_pool() -> None:
    _IN_POOL.on = True


def digest(img: np.ndarray) -> tuple:
    """像素摘要(含尺寸和类型):两块图摘要相同就当作像素完全一样。"""
    return img.shape, img.dtype.str, hashlib.blake2b(np.ascontiguousarray(img).tobytes(), digest_size=16).digest()


class Memo:
    """最近用过的 size 条结果,线程安全。"""

    def __init__(self, size: int = 256):
        self.size = size
        self._data: OrderedDict[Hashable, object] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0

    def get(self, key: Hashable, default=None):
        with self._lock:
            if key not in self._data:
                return default
            self._data.move_to_end(key)
            self.hits += 1
            return self._data[key]

    def put(self, key: Hashable, value) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.size:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        return len(self._data)

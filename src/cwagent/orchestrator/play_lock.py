"""同一登录会话里只允许一个对局操作游戏:网页开局、命令行 cwagent play、另一份便携版不能同时动键鼠。

Windows 上用命名互斥量(只占内核对象、不要线程所有权,开局和收尾可以在不同线程);持有它的进程退出、
崩溃时系统自动回收,不会残留。其他平台没有游戏可操作,只在本进程里互斥(便于测试)。
"""

from __future__ import annotations

import sys
import threading
from contextlib import contextmanager

NAME = r"Local\cwagent.play.v1"
BUSY = "已有对局在操作游戏(可能是命令行或另一份 cwagent 启动的),先停掉它再开局"
_ERROR_ALREADY_EXISTS = 183

_local_lock = threading.Lock()
_local_held: set[str] = set()


class GameLease:
    """一次开局占用的操作权。release() 可重复调用。"""

    def __init__(self, name: str, handle=None):
        self.name = name
        self._handle = handle
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self._handle is not None:
            _close(self._handle)
        else:
            with _local_lock:
                _local_held.discard(self.name)


def acquire(name: str = NAME) -> GameLease:
    """拿到操作权,已被占用时抛 RuntimeError(BUSY)。"""
    if sys.platform == "win32":
        handle, existed = _create(name)
        if existed:
            _close(handle)
            raise RuntimeError(BUSY)
        return GameLease(name, handle)
    with _local_lock:
        if name in _local_held:
            raise RuntimeError(BUSY)
        _local_held.add(name)
    return GameLease(name)


@contextmanager
def held(name: str = NAME):
    lease = acquire(name)
    try:
        yield lease
    finally:
        lease.release()


def _kernel32():
    import ctypes
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [w.LPVOID, w.BOOL, w.LPCWSTR]
    kernel.CreateMutexW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    return ctypes, kernel


def _create(name: str):
    ctypes, kernel = _kernel32()
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, name)
    error = ctypes.get_last_error()
    if not handle:
        raise RuntimeError(f"无法确认游戏操作权(Windows 错误 {error})")
    return handle, error == _ERROR_ALREADY_EXISTS


def _close(handle) -> None:
    _ctypes, kernel = _kernel32()
    kernel.CloseHandle(handle)

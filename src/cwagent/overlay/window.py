"""Windows 上的悬浮窗窗口:分层窗口,逐像素透明,鼠标完全穿透,永不激活,不进截图。

- 扩展样式 WS_EX_LAYERED | WS_EX_TRANSPARENT(穿透)| WS_EX_NOACTIVATE(不抢前台)| WS_EX_TOOLWINDOW(不进任务栏和 Alt+Tab)
  | WS_EX_TOPMOST;agent 的 SendInput 点在它上面时落到下面的游戏,游戏一直在前台。
- 内容用 UpdateLayeredWindow 贴一张预乘透明度的 32 位位图。
- SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE):截屏(mss 兜底、OBS 显示器采集、远程桌面)都看不到它;
  Windows 10 2004 起才有,设置失败时 excluded 为 False,由服务决定不叠进游戏。
窗口在自己的线程里建并处理消息,别的线程只通过 show / hide 投递。
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes as wt

import numpy as np
from PIL import Image

WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = 0x8, 0x20, 0x80
WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x80000, 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
WM_DESTROY, WM_CLOSE, WM_NCHITTEST, WM_MOUSEACTIVATE = 0x0002, 0x0010, 0x0084, 0x0021
WM_APP_SHOW, WM_APP_HIDE = 0x8001, 0x8002
HTTRANSPARENT, MA_NOACTIVATE = -1, 3
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
ULW_ALPHA, AC_SRC_ALPHA = 0x2, 0x1

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_int32), ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def _bind(dll, name, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, list(argtypes)
    return fn


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_GetModuleHandleW = _bind(_kernel32, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
_RegisterClassW = _bind(_user32, "RegisterClassW", wt.ATOM, ctypes.POINTER(_WNDCLASSW))
_UnregisterClassW = _bind(_user32, "UnregisterClassW", wt.BOOL, wt.LPCWSTR, wt.HINSTANCE)
_CreateWindowExW = _bind(_user32, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                         ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE,
                         wt.LPVOID)
_DefWindowProcW = _bind(_user32, "DefWindowProcW", ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_DestroyWindow = _bind(_user32, "DestroyWindow", wt.BOOL, wt.HWND)
_PostMessageW = _bind(_user32, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_PostQuitMessage = _bind(_user32, "PostQuitMessage", None, ctypes.c_int)
_GetMessageW = _bind(_user32, "GetMessageW", wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_TranslateMessage = _bind(_user32, "TranslateMessage", wt.BOOL, ctypes.POINTER(wt.MSG))
_DispatchMessageW = _bind(_user32, "DispatchMessageW", ctypes.c_ssize_t, ctypes.POINTER(wt.MSG))
_ShowWindow = _bind(_user32, "ShowWindow", wt.BOOL, wt.HWND, ctypes.c_int)
_SetWindowPos = _bind(_user32, "SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                      ctypes.c_int, ctypes.c_int, wt.UINT)
_SetWindowDisplayAffinity = _bind(_user32, "SetWindowDisplayAffinity", wt.BOOL, wt.HWND, wt.DWORD)
_UpdateLayeredWindow = _bind(_user32, "UpdateLayeredWindow", wt.BOOL, wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT),
                             ctypes.POINTER(wt.SIZE), wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF,
                             ctypes.POINTER(_BLENDFUNCTION), wt.DWORD)
_GetDC = _bind(_user32, "GetDC", wt.HDC, wt.HWND)
_ReleaseDC = _bind(_user32, "ReleaseDC", ctypes.c_int, wt.HWND, wt.HDC)
_CreateCompatibleDC = _bind(_gdi32, "CreateCompatibleDC", wt.HDC, wt.HDC)
_DeleteDC = _bind(_gdi32, "DeleteDC", wt.BOOL, wt.HDC)
_CreateDIBSection = _bind(_gdi32, "CreateDIBSection", wt.HBITMAP, wt.HDC, ctypes.POINTER(_BITMAPINFOHEADER),
                          wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
_SelectObject = _bind(_gdi32, "SelectObject", wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_DeleteObject = _bind(_gdi32, "DeleteObject", wt.BOOL, wt.HGDIOBJ)
_MonitorFromWindow = _bind(_user32, "MonitorFromWindow", wt.HMONITOR, wt.HWND, wt.DWORD)
_GetMonitorInfoW = _bind(_user32, "GetMonitorInfoW", wt.BOOL, wt.HMONITOR, ctypes.POINTER(_MONITORINFO))


def work_area(hwnd) -> tuple[int, int, int, int] | None:
    """窗口所在显示器的工作区(去掉任务栏):(左, 上, 右, 下)。"""
    mon = _MonitorFromWindow(hwnd, 2)   # MONITOR_DEFAULTTONEAREST
    info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
    if not mon or not _GetMonitorInfoW(mon, ctypes.byref(info)):
        return None
    r = info.rcWork
    return r.left, r.top, r.right, r.bottom


def premultiplied_bgra(image: Image.Image) -> bytes:
    """UpdateLayeredWindow 要预乘透明度的 BGRA。"""
    a = np.asarray(image.convert("RGBA"), dtype=np.uint16)
    alpha = a[..., 3]
    out = np.empty(a.shape, dtype=np.uint8)
    for src, dst in ((2, 0), (1, 1), (0, 2)):
        out[..., dst] = (a[..., src] * alpha + 127) // 255
    out[..., 3] = alpha
    return out.tobytes()


class LayeredWindow:
    def __init__(self, title: str = "cwagent 悬浮窗", *, exclude: bool = True):
        """exclude=False 只用于调试(要截到悬浮窗本身的效果图时)。"""
        self.title = title
        self.exclude = exclude
        self.hwnd = None
        self.excluded = False         # 不进截图(WDA_EXCLUDEFROMCAPTURE 设置成功)
        self.error: str | None = None
        self._frame: tuple[Image.Image, int, int] | None = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._visible = False
        self._proc = WNDPROC(self._wndproc)   # 留着引用,回调不能被回收
        self._class = f"CwagentOverlay{id(self)}"
        self._thread = threading.Thread(target=self._run, name="overlay-window", daemon=True)

    def start(self) -> None:
        """建窗口;失败抛 OSError。"""
        self._thread.start()
        self._ready.wait(5)
        if self.error or not self.hwnd:
            raise OSError(self.error or "悬浮窗窗口没有建起来")

    def show(self, image: Image.Image, x: int, y: int) -> None:
        with self._lock:
            self._frame = (image, x, y)
        if self.hwnd:
            _PostMessageW(self.hwnd, WM_APP_SHOW, 0, 0)

    def hide(self) -> None:
        if self.hwnd and self._visible:
            _PostMessageW(self.hwnd, WM_APP_HIDE, 0, 0)

    def close(self) -> None:
        if self.hwnd:
            _PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(2)

    # -------------------------------------------------------------- 窗口线程

    def _run(self) -> None:
        instance = _GetModuleHandleW(None)
        registered = False
        try:
            wc = _WNDCLASSW(lpfnWndProc=self._proc, hInstance=instance, lpszClassName=self._class)
            if not _RegisterClassW(ctypes.byref(wc)):
                raise ctypes.WinError(ctypes.get_last_error())
            registered = True
            ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
            hwnd = _CreateWindowExW(ex, self._class, self.title, WS_POPUP, 0, 0, 1, 1, None, None, instance, None)
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self.hwnd = hwnd
            self.excluded = self.exclude and bool(_SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
        except OSError as e:
            self.error = f"{type(e).__name__}: {e}"
            self._ready.set()
            if registered:
                _UnregisterClassW(self._class, instance)
            return
        self._ready.set()
        msg = wt.MSG()
        while _GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _TranslateMessage(ctypes.byref(msg))
            _DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None
        _UnregisterClassW(self._class, instance)

    def _wndproc(self, hwnd, message, wparam, lparam):
        try:
            if message == WM_APP_SHOW:
                self._apply(hwnd)
                return 0
            if message == WM_APP_HIDE:
                _ShowWindow(hwnd, SW_HIDE)
                self._visible = False
                return 0
            if message == WM_NCHITTEST:
                return HTTRANSPARENT
            if message == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if message == WM_CLOSE:
                _DestroyWindow(hwnd)
                return 0
            if message == WM_DESTROY:
                _PostQuitMessage(0)
                return 0
        except Exception as e:  # noqa: BLE001 - 回调里抛出会让进程崩掉:记下来,窗口照旧
            self.error = f"{type(e).__name__}: {e}"
            return 0
        return _DefWindowProcW(hwnd, message, wparam, lparam)

    def _apply(self, hwnd) -> None:
        with self._lock:
            frame, self._frame = self._frame, None
        if frame is None:
            return
        image, x, y = frame
        w, h = image.size
        data = premultiplied_bgra(image)
        screen = _GetDC(None)
        mem = _CreateCompatibleDC(screen)
        header = _BITMAPINFOHEADER(biSize=ctypes.sizeof(_BITMAPINFOHEADER), biWidth=w, biHeight=-h, biPlanes=1,
                                   biBitCount=32, biCompression=0)
        bits = ctypes.c_void_p()
        bitmap = _CreateDIBSection(screen, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        try:
            if not bitmap or not bits:
                raise ctypes.WinError(ctypes.get_last_error())
            ctypes.memmove(bits, data, len(data))
            old = _SelectObject(mem, bitmap)
            blend = _BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
            ok = _UpdateLayeredWindow(hwnd, screen, ctypes.byref(wt.POINT(x, y)), ctypes.byref(wt.SIZE(w, h)), mem,
                                      ctypes.byref(wt.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)
            _SelectObject(mem, old)
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if bitmap:
                _DeleteObject(bitmap)
            _DeleteDC(mem)
            _ReleaseDC(None, screen)
        if not self._visible:
            _ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            self._visible = True
        # 别的置顶窗口可能压上来:每次贴图都再声明一次置顶(不激活、不动位置大小)
        _SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

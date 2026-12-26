"""启动官方云·星穹铁道网页客户端。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import paths

CLOUD_URL = "https://sr.mihoyo.com/cloud/"
BROWSERS = ("edge", "chrome")


def _browser_candidates(name: str) -> list[Path]:
    env = os.environ
    roots = [
        Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
        Path(env.get("PROGRAMFILES", r"C:\Program Files")),
        Path(env.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")),
    ]
    if name == "edge":
        return [root / "Microsoft" / "Edge" / "Application" / "msedge.exe" for root in roots]
    if name == "chrome":
        return [root / "Google" / "Chrome" / "Application" / "chrome.exe" for root in roots]
    raise ValueError(f"不支持的浏览器: {name}")


def browser_executable(browser: str = "auto") -> tuple[str, Path]:
    """按 Edge、Chrome 的顺序找已安装的浏览器。"""
    if sys.platform != "win32":
        raise RuntimeError("云·星穹铁道客户端只能在 Windows 上打开")
    names = BROWSERS if browser == "auto" else (browser,)
    for name in names:
        if name not in BROWSERS:
            raise ValueError("浏览器只能是 auto、edge 或 chrome")
        for path in _browser_candidates(name):
            if path.is_file():
                return name, path
    if browser == "auto":
        raise RuntimeError("没有找到 Microsoft Edge 或 Google Chrome，请先安装其中一个")
    raise RuntimeError(f"没有找到 {browser}，请先安装后重试")


def _start_as_desktop_user(executable: Path, args: list[str]) -> None:
    """从 Explorer 的普通用户令牌启动浏览器,不让管理员服务提升浏览器权限。"""
    import ctypes
    from ctypes import wintypes as wt

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR),
            ("lpTitle", wt.LPWSTR), ("dwX", wt.DWORD), ("dwY", wt.DWORD),
            ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD), ("dwXCountChars", wt.DWORD),
            ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD), ("dwFlags", wt.DWORD),
            ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD), ("lpReserved2", ctypes.POINTER(wt.BYTE)),
            ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE), ("hStdError", wt.HANDLE),
        ]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE),
                    ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    user32.FindWindowW.restype = wt.HWND
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.OpenProcessToken.restype = wt.BOOL
    advapi32.CreateProcessWithTokenW.argtypes = [
        wt.HANDLE, wt.DWORD, wt.LPCWSTR, wt.LPWSTR, wt.DWORD, wt.LPVOID,
        wt.LPCWSTR, ctypes.POINTER(StartupInfo), ctypes.POINTER(ProcessInfo),
    ]
    advapi32.CreateProcessWithTokenW.restype = wt.BOOL
    tray = user32.FindWindowW("Shell_TrayWnd", None)
    if not tray:
        raise RuntimeError("没有找到当前登录桌面，无法以普通权限启动云游戏浏览器")
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(tray, ctypes.byref(pid))
    explorer = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not explorer:
        raise ctypes.WinError(ctypes.get_last_error())
    token = wt.HANDLE()
    process = ProcessInfo()
    try:
        access = 0x0001 | 0x0002 | 0x0008  # TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_QUERY
        if not advapi32.OpenProcessToken(explorer, access, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        startup = StartupInfo(cb=ctypes.sizeof(StartupInfo), lpDesktop="winsta0\\default")
        command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
        if not advapi32.CreateProcessWithTokenW(token, 0, str(executable), command_line, 0,
                                                 None, str(executable.parent), ctypes.byref(startup),
                                                 ctypes.byref(process)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        if process.hThread:
            kernel32.CloseHandle(process.hThread)
        if process.hProcess:
            kernel32.CloseHandle(process.hProcess)
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(explorer)


def open_cloud(browser: str = "auto") -> str:
    """以当前登录用户的普通权限,用独立浏览器资料目录打开云游戏。"""
    name, executable = browser_executable(browser)
    profile = paths.data_dir() / "cloud-browser"
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        str(executable),
        f"--user-data-dir={profile}",
        f"--app={CLOUD_URL}",
        "--start-fullscreen",
        "--window-position=0,0",
        "--window-size=1920,1080",
        "--force-device-scale-factor=1",
        "--no-first-run",
    ]
    import ctypes

    if ctypes.windll.shell32.IsUserAnAdmin():
        _start_as_desktop_user(executable, args)
    else:
        subprocess.Popen(args, close_fds=True)
    return name

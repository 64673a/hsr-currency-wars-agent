"""一键更新后重启服务的小程序(由 update.spawn_restart 用基础解释器单独运行,只用标准库)。

等旧服务退出 → 依赖有变化时 uv sync → 用原来的命令行参数重新启动服务,输出接着写到原来的位置:
原来重定向到文件的接着追加到那个文件(不弹窗口),原来在终端里的开一个最小化的新终端,其他情况写到 data/serve.log。
过程记在 data/update/restart.log。

不能 import cwagent 或 .venv 里的任何包:uv sync 要替换它们,Windows 上被占用的文件换不了。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

WAIT = 120


def wait_exit(pid: int, timeout: float = WAIT) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not handle:
            return True   # 已经没有这个进程了
        try:
            return kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.5)
    return False


def kill(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass


def open_output(path: str, timeout: float):
    """追加打开服务原来的输出文件。计划任务里 serve.bat 的 cmd 用「>」重定向时独占着这个文件,
    要等 cwagent.exe 和 cmd 都退出才放开(只比服务进程晚一点),这期间打不开就重试。"""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return open(path, "ab")
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def launch(plan: dict, say) -> int:
    argv, cwd = plan["argv"], plan["cwd"]
    kw: dict = {"cwd": cwd, "stdin": subprocess.DEVNULL}
    win = sys.platform == "win32"
    if plan["output"] == "console" and win:
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 7   # SW_SHOWMINNOACTIVE:最小化、不抢焦点,不挡游戏窗口
        return subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=info, **kw).pid
    out = plan["stdout"] if plan["output"] == "file" and plan.get("stdout") else plan["fallback_log"]
    try:
        f = open_output(out, plan.get("output_wait", 60))
    except OSError as e:
        say(f"打不开 {out}({e}),改写到 {plan['fallback_log']}")
        out = plan["fallback_log"]
        os.makedirs(os.path.dirname(out), exist_ok=True)
        f = open(out, "ab")
    say(f"服务的输出写到 {out}")
    with f:
        if win:   # 有隐藏的控制台,服务再起的 ffmpeg、MediaMTX 也不会弹窗口
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            return subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, creationflags=flags, **kw).pid
        return subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, **kw).pid


def main(plan_file: str) -> None:
    with open(plan_file, encoding="utf-8") as f:
        plan = json.load(f)
    os.makedirs(os.path.dirname(plan["log"]), exist_ok=True)
    log = open(plan["log"], "a", encoding="utf-8")

    def say(message: str) -> None:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
        log.flush()

    pid = plan["pid"]
    say(f"等服务(进程 {pid})退出")
    if not wait_exit(pid):
        say(f"等了 {WAIT} 秒还没退出,强制结束")
        kill(pid)
        wait_exit(pid, 10)
    if plan.get("uv"):
        say("安装依赖:uv sync")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            r = subprocess.run([plan["uv"], "sync"], cwd=plan["root"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=900, creationflags=flags)
            say((r.stdout + r.stderr).strip()[-2000:] or "(没有输出)")
            if r.returncode != 0:
                say(f"uv sync 失败(退出码 {r.returncode}),仍然尝试启动服务")
        except (OSError, subprocess.TimeoutExpired) as e:
            say(f"uv sync 没能运行:{e},仍然尝试启动服务")
    try:
        say(f"启动服务:{' '.join(plan['argv'])}")
        say(f"服务已启动(进程 {launch(plan, say)})")
    except OSError as e:
        say(f"服务没能启动:{e}")


if __name__ == "__main__":
    main(sys.argv[1])

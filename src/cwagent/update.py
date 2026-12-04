"""版本信息、检查更新和源码版的一键更新(2026-12-04 维护者定)。

- 便携版跟着正式发布走:和 GitHub 最新的正式发布比版本号,只给发布页链接,不自动下载。
- 源码版(git 克隆,多数用户是让 AI 助手照 README 装的):和远端分支比提交,有新提交时由用户确认后一键更新:
  git pull --ff-only → 网页有改动就下载 CI 构建好的网页包 → 起一个只用标准库的小程序(restart.py),
  服务退出后由它在依赖有变化时 uv sync(服务运行时 .venv 里的 cwagent.exe 被占用,Windows 上 uv sync 会失败),
  再用原来的命令行参数把服务拉起来。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from . import __version__, github, paths

SYNC_FILES = ("pyproject.toml", "uv.lock", ".python-version")   # 这些变了要 uv sync
WEB_WAIT = 150     # 网页刚改过时,CI 构建网页包大约半分钟;最多等这么久
Progress = Callable[[str, str], None]


# ---------------------------------------------------------------- git

def git(*args: str, timeout: float = 30) -> str:
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=paths.root(), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except FileNotFoundError:
        raise RuntimeError("找不到 git") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} 超时(连不上 GitHub?)") from None
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} 失败:{(r.stderr or r.stdout).strip()[-500:]}")
    return r.stdout.strip()


def local_commit() -> str | None:
    """git 克隆时当前的提交(短);便携包没有。"""
    if not paths.is_git_checkout():
        return None
    try:
        return git("rev-parse", "--short", "HEAD", timeout=5) or None
    except RuntimeError:
        return None


def info() -> dict:
    return {"version": __version__, "commit": local_commit(), "install": "git" if paths.is_git_checkout() else "package",
            "repo": github.repo_url()}


def _remote_version(ref: str) -> str | None:
    import tomllib

    try:
        return tomllib.loads(git("show", f"{ref}:pyproject.toml"))["project"]["version"]
    except (RuntimeError, KeyError, ValueError):
        return None


def check_git(*, fetch: bool = True) -> dict:
    """和当前分支跟踪的远端分支比。state:newer 远端有新提交 / latest 一样 / ahead 本地有没推送的提交 /
    diverged 两边都有新提交(不能快进,要自己处理)。"""
    if fetch:
        git("fetch", "--quiet", timeout=60)
    try:
        upstream = git("rev-parse", "--abbrev-ref", "@{u}")
    except RuntimeError:
        raise RuntimeError("当前分支没有跟踪远端分支,没法检查更新") from None
    ahead, behind = (int(x) for x in git("rev-list", "--left-right", "--count", "HEAD...@{u}").split())
    state = "diverged" if ahead and behind else "newer" if behind else "ahead" if ahead else "latest"
    commits = []
    for line in git("log", "--format=%h%x09%cI%x09%s", "-n", "30", "HEAD..@{u}").splitlines() if behind else []:
        h, date, subject = (line.split("\t", 2) + ["", ""])[:3]
        commits.append({"hash": h, "date": date, "subject": subject})
    changed = git("diff", "--name-only", "HEAD", "@{u}").splitlines() if behind else []
    return {"install": "git", "state": state, "current": __version__, "commit": local_commit(), "upstream": upstream,
            "latest": _remote_version("@{u}") or __version__, "behind": behind, "ahead": ahead, "commits": commits,
            "needs_sync": any(f in SYNC_FILES for f in changed), "web_changed": any(f.startswith("web/") for f in changed)}


def check_release(current: str = __version__, *, transport: httpx.BaseTransport | None = None) -> dict:
    """便携版:state newer 有新版本 / latest 已是最新 / ahead 本机比最新发布还新。连不上时抛 RuntimeError。"""
    release = github.latest_release(transport=transport)
    latest, mine = github.parse_version(release["tag"]), github.parse_version(current)
    if latest is None or mine is None:
        raise RuntimeError(f"认不出版本号:最新发布 {release['tag'] or '(空)'},本机 {current}")
    state = "newer" if latest > mine else "latest" if latest == mine else "ahead"
    package = next((a for a in release["assets"] if a["name"].endswith(".zip")), None)
    return {"install": "package", "state": state, "current": current, "latest": release["tag"].lstrip("v"),
            "url": release["url"], "published_at": release["published_at"], "notes": release["notes"],
            "size": package["size"] if package else None}


def check(*, transport: httpx.BaseTransport | None = None) -> dict:
    return check_git() if paths.is_git_checkout() else check_release(transport=transport)


# ---------------------------------------------------------------- 一键更新(源码版)

def find_uv() -> str | None:
    """uv run 启动时环境变量 UV 就是它自己;计划任务直接跑 cwagent.exe 时从 PATH 和默认安装位置找。"""
    for candidate in (os.environ.get("UV"), shutil.which("uv"),
                      str(Path.home() / ".local" / "bin" / ("uv.exe" if sys.platform == "win32" else "uv"))):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _web_fresh(built: str | None) -> bool:
    """下载到的网页包是不是已经包含本地最后一次改网页的提交。"""
    last = git("log", "-1", "--format=%H", "--", "web/")
    if not built or not last or built == last:
        return bool(built) or not last
    r = subprocess.run(["git", "merge-base", "--is-ancestor", last, built], cwd=paths.root(), capture_output=True)
    return r.returncode != 1   # 128:本地还没有这个提交,说明构建用的是更新的代码


def update_web(progress: Progress, *, download: Callable[..., dict] | None = None, wait: float = WEB_WAIT,
               sleep: Callable[[float], None] = time.sleep) -> bool:
    """下载网页包,直到它包含本地最后一次改网页的提交(CI 还在构建时等一会儿)。等不到返回 False。"""
    if download is None:
        from .webdist import download
    deadline = time.monotonic() + wait
    while True:
        built = download(progress=lambda _m: None).get("commit")
        if _web_fresh(built):
            return True
        if time.monotonic() >= deadline:
            return False
        progress("web", "等网页构建完成")
        sleep(15)


def stdout_target() -> tuple[str, str | None]:
    """服务的输出去哪了:("file", 路径) 重定向到文件(计划任务里的 serve.bat);("console", None) 终端;
    ("other", None) 管道等(AI 助手的终端)。重启后接着写到同一个地方。"""
    try:
        fd = sys.stdout.fileno()
    except (AttributeError, OSError, ValueError):
        return "other", None
    if os.isatty(fd):
        return "console", None
    path = None
    if sys.platform == "win32":
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        kernel32 = ctypes.windll.kernel32
        if kernel32.GetFileType(handle) == 1:   # FILE_TYPE_DISK
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.GetFinalPathNameByHandleW(handle, buf, 1024, 0):
                path = buf.value.removeprefix("\\\\?\\")
    else:
        try:
            path = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            path = None
    return ("file", path) if path and Path(path).is_file() else ("other", None)


def restart_plan(uv: str | None) -> dict:
    """交给 restart.py 的重启计划:等哪个进程退出、要不要 uv sync、用什么命令和输出位置重新启动。"""
    kind, out = stdout_target()
    folder = paths.data_dir() / "update"
    return {"pid": os.getpid(), "root": str(paths.root()), "cwd": os.getcwd(), "uv": uv,
            "argv": [sys.executable, "-m", "cwagent", *sys.argv[1:]], "output": kind, "stdout": out,
            "fallback_log": str(paths.data_dir() / "serve.log"), "log": str(folder / "restart.log")}


def spawn_restart(plan: dict) -> None:
    """起 restart.py。用基础解释器而不是 .venv 里的:uv sync 时不能有程序占着 .venv 里的文件。"""
    folder = Path(plan["log"]).parent
    folder.mkdir(parents=True, exist_ok=True)
    plan_file = folder / "restart.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    python = getattr(sys, "_base_executable", None) or sys.executable
    cmd = [python, "-I", str(Path(__file__).with_name("restart.py")), str(plan_file)]   # -I:不把脚本目录加进 sys.path
    kw: dict = {"cwd": plan["root"], "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:   # 计划任务的进程在作业对象里,任务结束时可能被一起结束;能脱离就脱离
            subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)   # CREATE_BREAKAWAY_FROM_JOB
            return
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **kw)
    else:
        subprocess.Popen(cmd, start_new_session=True, **kw)


def apply_git(progress: Progress, *, stop_play: Callable[[], None], shutdown: Callable[[], None],
              spawn: Callable[[dict], None] = spawn_restart, web: Callable[[Progress], bool] = update_web) -> dict:
    """一键更新(在后台任务里跑):拉代码、换网页、安排重启,然后让服务退出。"""
    progress("check", "检查远端")
    found = check_git()
    if found["state"] != "newer":
        raise RuntimeError({"latest": "已是最新", "ahead": "本地有没推送的提交,不需要更新",
                            "diverged": "本地和远端各有新提交,不能自动合并,请手动处理"}[found["state"]])
    uv = find_uv() if found["needs_sync"] else None
    if found["needs_sync"] and uv is None:
        raise RuntimeError("这次更新改了依赖,但找不到 uv,请手动运行 git pull 和 uv sync")
    progress("stop", "结束对局")
    stop_play()
    before = git("rev-parse", "--short", "HEAD")
    progress("pull", "拉取代码")
    git("pull", "--ff-only", "--quiet", timeout=180)
    after = git("rev-parse", "--short", "HEAD")
    warnings = []
    if found["web_changed"]:
        progress("web", "下载网页界面")
        try:
            if not web(progress):
                warnings.append("网页界面还没构建好,用的是旧的;稍后运行 cwagent web download")
        except (httpx.HTTPError, RuntimeError, OSError) as e:
            warnings.append(f"网页界面没更新:{e}")
    progress("restart", "重启服务" + ("(先安装依赖)" if uv else ""))
    spawn(restart_plan(uv))
    threading.Timer(1.0, shutdown).start()   # 先让前端读到这一步的结果
    return {"from": before, "to": after, "needs_sync": bool(uv), "warnings": warnings}

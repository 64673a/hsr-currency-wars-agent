"""把悬浮窗跑起来:serve 进程里的一个后台线程,每 1/8 秒看一眼对局和游戏窗口,有变化才重画。

显示条件:设置里开着、没被热键切到隐藏、有进行中的对局(或刚结束 15 秒内)、游戏窗口可见没最小化、游戏在前台
(别的程序在前台时隐藏,免得盖住用户正在用的窗口)。叠进游戏要求悬浮窗不进截图(window.excluded),否则只贴在旁边。
热键(Ctrl+Alt+H,被占用时换候选)在完整、精简(只留状态行)、隐藏之间轮换。
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import OverlaySettings
from ..orchestrator.stop_plan import LABELS
from .placement import place
from .render import Rendered, Style, draw_spinner, render
from .state import View, build, find_run

TICK = 0.125            # 加载圈每秒 8 帧
READ_EVERY = 2          # 每 2 个 tick 读一次对局文件(0.25 秒,和 pending.json 的最快更新间隔一样)
FIND_EVERY = 1.0        # 多久重新找一次要显示的对局
TOGGLE_HOTKEYS = ["ctrl+alt+h", "ctrl+alt+j", "ctrl+shift+h"]
MODES = ("full", "compact", "hidden")


def _hotkey_title(spec: str | None) -> str:
    return "+".join(p.upper() if len(p) <= 3 else p.title() for p in spec.split("+")) if spec else ""


class OverlayService:
    def __init__(self, runs_root: Path, settings: OverlaySettings,
                 status: Callable[[], dict[str, Any]] | None = None, log: Callable[[str], None] = print):
        self.root = runs_root
        self.settings = settings
        self.status = status or (lambda: {})
        self.log = log
        self.mode = "full"
        self.hotkey: str | None = None
        self.error: str | None = None
        self.excluded: bool | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -------------------------------------------------------------- 对外

    def start(self) -> str | None:
        """开始;不能用时返回原因(只支持 Windows)。设置里关着也照样起线程,打开设置后立刻生效。"""
        if sys.platform != "win32":
            return "游戏内悬浮窗只支持 Windows"
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="overlay", daemon=True)
            self._thread.start()
        return None

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(3)

    def apply(self, settings: OverlaySettings) -> None:
        """网页上改了设置。重新打开时回到完整模式。"""
        if settings.enabled and not self.settings.enabled:
            self.mode = "full"
        self.settings = settings

    def toggle(self) -> None:
        self.mode = MODES[(MODES.index(self.mode) + 1) % len(MODES)]

    def info(self) -> dict[str, Any]:
        return {"available": sys.platform == "win32", "running": self._thread is not None and self._thread.is_alive(),
                "mode": self.mode, "hotkey": _hotkey_title(self.hotkey), "excluded": self.excluded,
                "error": self.error}

    # -------------------------------------------------------------- 线程

    def _footer(self) -> str:
        stop = _hotkey_title(self.status().get("hotkey")) or "Ctrl+Alt+F10"
        parts = [f"{stop} 停止"]
        if self.hotkey:
            parts.append(f"{_hotkey_title(self.hotkey)} 切换")
        return " · ".join(parts)

    def _stop_note(self) -> str:
        mode = self.status().get("stop_mode")
        return f"已预约{LABELS[mode]}停止" if mode in LABELS else ""

    def _paused(self) -> str:
        return "已暂停" if self.status().get("paused") else ""

    def _run(self) -> None:
        from ..capture import windows as win
        from .window import LayeredWindow, work_area

        win.set_dpi_awareness()
        window = LayeredWindow()
        try:
            window.start()
        except OSError as e:
            self.error = f"悬浮窗窗口建不起来:{e}"
            self.log(self.error)
            return
        self.excluded = window.excluded
        if not window.excluded:
            self.log("悬浮窗设置不进截图失败(要 Windows 10 2004 及以上):只贴在游戏旁边,不叠进游戏")
        self.hotkey = win.register_hotkey(TOGGLE_HOTKEYS, self.toggle)
        game = None
        game_client: str | None = None
        found = None
        next_find = 0.0
        tick = 0
        last: tuple | None = None          # 上次画的内容、位置、样式;一样就不重画
        shown: Rendered | None = None
        pos = (0, 0)
        angle = -90.0

        def hide() -> None:
            nonlocal last
            window.hide()
            last = None

        def spin() -> None:               # 只转加载圈:在缓存的图上重画那一小块
            nonlocal angle
            if shown is None or not shown.spinners:
                return
            angle = (angle + 45) % 360
            frame = shown.image.copy()
            for sp in shown.spinners:
                draw_spinner(frame, sp, angle)
            window.show(frame, *pos)

        try:
            while not self._stop.wait(TICK):
                tick += 1
                try:
                    s = self.settings
                    if not s.enabled or self.mode == "hidden":
                        hide()
                        continue
                    if tick % READ_EVERY and last is not None:
                        spin()
                        continue
                    now = time.time()
                    if now >= next_find:
                        found, next_find = find_run(self.root, now), now + FIND_EVERY
                        client = self.status().get("client", "local")
                        if client != game_client:
                            game, game_client = None, client
                        if game is None or not win.is_visible(game):
                            game = (win.find_cloud_game_window() if client == "cloud" else win.find_game_window())
                    if found is None or game is None:
                        hide()
                        continue
                    info = win.window_info(game)
                    if info.minimized or not info.foreground:
                        hide()
                        continue
                    work = work_area(game) or (info.left, info.top, info.left + info.width, info.top + info.height)
                    spot = place((info.left, info.top, info.width, info.height), work, position=s.position,
                                 size=s.size, allow_inside=window.excluded)
                    if spot is None:
                        hide()
                        continue
                    run_dir, meta, is_live = found
                    view = build(run_dir, meta, is_live, stop_note=self._stop_note(), paused=self._paused())
                    compact = self.mode == "compact" or (view.battle and s.battle_compact)
                    style = Style(scale=spot.scale, opacity=1.0 if spot.beside else s.opacity, footer=self._footer())
                    elapsed = int(now - view.since) if view.since else None
                    key = (view, elapsed, spot, compact, style)
                    if key == last:
                        spin()
                        continue
                    shown = render(view, style, max_height=spot.max_height, now=now, compact=compact)
                    pos = (spot.x, spot.y)
                    window.show(shown.image, *pos)
                    last = key
                    if window.error and f"悬浮窗窗口出错:{window.error}" != self.error:
                        self.error = f"悬浮窗窗口出错:{window.error}"
                        self.log(self.error)
                except Exception as e:  # noqa: BLE001 - 一次出错不影响服务和对局:记下来,藏起来,过一秒再试
                    message = f"悬浮窗出错:{type(e).__name__}: {e}"
                    if message != self.error:
                        self.error = message
                        self.log(message)
                    hide()
                    self._stop.wait(1)
        finally:
            window.close()


def sample_view() -> View:
    """设置页预览用:没有对局记录时画这一份(一条接近 P90 长度的真实备战决策)。"""
    from .state import ActionView

    return View(
        status="正在执行操作", tone="busy", since=time.time() - 3, where="1-9 · 备战",
        meta="第 80 步 · 回合 14 第 2 轮 · 示例模型",
        analysis="1-9 首领备战，备战席已满，必须先腾格。备战席上 海瑟音、云璃、星期日 都不在 G16 6击破流萤终阵里，"
                 "卖掉各回 2 金（共 +6 → 36 金）并腾出 3 格让暂放的角色和道具进场。装备栏的幸运星还没人穿，"
                 "会触发「库藏生锈」给对方加成，把它穿到没有装备的忘归人（前台4号）身上。",
        actions=[ActionView("卖掉备战席9号", "海瑟音不在 G16 阵容，卖掉回 2 金并腾格", "done"),
                 ActionView("卖掉备战席8号", "云璃不在 G16 阵容，卖掉回 2 金并腾格", "done"),
                 ActionView("卖掉备战席7号", "星期日不在 G16 阵容，卖掉回 2 金并腾格", "running"),
                 ActionView("装备「幸运星」→ 前台4号", "没人穿的幸运星会触发库藏生锈，穿给无装备的忘归人", "pending")],
        notes="开局经济过热（奖励=扑满）。1-3 击破星徽套组 → G16 6击破流萤方向。阵容：前台 流萤2★/灵砂/波提欧/忘归人；"
              "后台 大丽花/桂乃芬2★。计划：打完首领进入第二位面有 1 次重选；攒钱升 7 上花火/刻律德菈，凑击破 6 档，"
              "装备按 反重力皮靴→光速螺旋桨→蓄能帆 给流萤。",
        notes_step=71)

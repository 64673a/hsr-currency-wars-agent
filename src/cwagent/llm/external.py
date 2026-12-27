"""外部 agent:把模型调用交给通过 MCP 连上来的 agent 工具(DSH、Claude Code、Codex、Antigravity 等)。设计见 docs/TECH_DESIGN.md 8.2。

对局线程照常调用 complete();模型档案是外部 agent 时,complete() 把这一轮的新内容放进信箱,等 agent 用 act 回答。
MCP 那边用 take() 取局面、answer() 交回答(server/mcp.py)。同一时间只跑一局,所以整个进程只有一个信箱 BRIDGE。
各个 agent 用连接地址里的 agent 参数区分(各接入的配置里写好),用的模型和思考强度由用户在网页上填(AgentBook)。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import ImageInput, LLMResponse, LLMStopped, Message, ToolCall, ToolSpec

EXTERNAL = "外部 agent"     # 网页上选的模型名,也是对局记录里的档案名
IDLE_SECONDS = 15 * 60      # 局面交出去后这么久没有任何 MCP 调用,就让对局暂停
UNNAMED = "未命名"          # 连接地址里没带 agent 参数的(用户自己写的 MCP 配置)


def agent_name(raw: str | None) -> str:
    """连接地址里的 agent 参数 -> agent 名字(只留字母数字和 . - _)。"""
    name = re.sub(r"[^\w.-]+", "-", (raw or "").strip())[:40].strip("-")
    return name or UNNAMED


class AgentBook:
    """连上来过的外部 agent,和用户在网页上给每个填的模型、思考强度(存在 data/external_agents.json)。
    agent 自己的界面里换了模型,由用户回网页改;这里不去读 agent 工具的配置。
    例外是本机的 Pi:它的扩展和网页共用一个配置文件,对局取局面时按那个文件更新(PlayController.bind_agent)。"""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, str]] | None = None

    def _load(self) -> dict[str, dict[str, str]]:
        if self._data is None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            self._data = {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
        return self._data

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def seen(self, name: str) -> None:
        """记下 agent 连上来的时间;第一次出现时存盘,之后只在内存里更新(每次工具调用都会来)。"""
        with self._lock:
            data = self._load()
            new = name not in data
            data.setdefault(name, {"model": "", "effort": ""})["last_seen"] = time.strftime("%Y-%m-%d %H:%M:%S")
            if new:
                self._save()

    def get(self, name: str) -> dict[str, str]:
        with self._lock:
            info = self._load().get(name) or {}
            return {"name": name, "model": info.get("model", ""), "effort": info.get("effort", ""),
                    "last_seen": info.get("last_seen", "")}

    def set(self, name: str, model: str, effort: str) -> dict[str, str]:
        """没连上来过的 agent 报 KeyError。"""
        with self._lock:
            info = self._load()[name]
            info.update(model=model, effort=effort)
            self._save()
        return self.get(name)

    def list(self) -> list[dict[str, str]]:
        """最近连上来的在前。"""
        with self._lock:
            names = list(self._load())
        return sorted((self.get(n) for n in names), key=lambda a: a["last_seen"], reverse=True)


@dataclass
class Turn:
    """一个等外部 agent 回答的局面。"""

    seq: int
    text: str
    opening: bool   # 回合的第一条消息(带本局档案)
    images: list[ImageInput] = field(default_factory=list)
    snapshot: str = ""


def new_content(messages: list[Message]) -> tuple[str, bool]:
    """外部 agent 自己保留对话,只需要上一次回答之后的新内容:回合开场,或执行结果 + 新界面,或重问。"""
    tail: list[Message] = []
    for m in reversed(messages):
        if m.role == "assistant":
            break
        tail.append(m)
    tail.reverse()
    return "\n\n".join(m.content for m in tail if m.content), len(tail) == len(messages)


class ExternalBridge:
    def __init__(self, idle_seconds: float = IDLE_SECONDS):
        self.idle_seconds = idle_seconds
        self.system = ""            # 最近一次的系统提示词(rules 工具返回它)
        self.last_seen = 0.0        # 最近一次 MCP 调用的时间
        self.agent_session = ""     # 正在下这一局的 agent 会话(外部 agent 插件的 hook 报上来的),新对局清空
        self.agent = ""             # 正在下这一局的 agent(连接地址里的 agent 参数),新对局清空
        self.agent_model = ""       # 用户给它填的模型,写进每一步的记录
        self._cond = threading.Condition()
        self._seq = 0
        self._turn: Turn | None = None
        self._reply: dict[str, Any] | None = None
        self._stop: threading.Event | None = None
        self._active = False
        self._ended: str | None = None
        self._snapshot = ""
        self._images: list[ImageInput] = []
        self._mcp_calls: list[dict[str, Any]] = []
        self.pause_id = 0           # 第几次暂停;MCP 那边据此知道这一次暂停告诉过 agent 没有
        self.told_id = 0            # 已经把第几次暂停告诉 agent 了
        self.listening = 0          # 正在等局面的 MCP 调用数(网页据此知道继续后 agent 收不收得到)
        self._held_turn: int | None = None   # 暂停时正等着回答的那一轮:继续后重新交出去时说明是暂停前的画面
        self._resumed = False       # 刚继续,还没告诉 agent

    # ------------------------------------------------------------ 对局一侧

    def begin(self, stop: threading.Event) -> None:
        with self._cond:
            self._stop, self._active, self._ended = stop, True, None
            self.system = ""
            self.agent_session = self.agent = self.agent_model = ""
            self._turn = self._reply = None
            self._snapshot, self._images = "", []
            self._mcp_calls = []
            self._held_turn, self._resumed, self.told_id = None, False, self.pause_id
            self.last_seen = time.time()
            self._cond.notify_all()

    def end(self, result: str) -> None:
        with self._cond:
            self._active, self._ended = False, result
            self.system = ""
            self._turn = self._reply = None
            self._cond.notify_all()

    def record_call(self, tool: str, *, chars: int, **extra: Any) -> None:
        """记录外部 agent 调用 rules / snapshot / lookup 的时间和返回长度,用于追踪压缩上下文后的重读行为。"""
        with self._cond:
            if not self._active:
                return
            entry: dict[str, Any] = {"ts": time.strftime("%H:%M:%S"), "tool": tool, "chars": chars}
            entry.update({k: v for k, v in extra.items() if v is not None and v != ""})
            self._mcp_calls.append(entry)

    def drain_calls(self) -> list[dict[str, Any]]:
        with self._cond:
            out, self._mcp_calls = self._mcp_calls, []
            return out

    @property
    def paused(self) -> bool:
        """对局暂停着(标志在 orchestrator/stop_plan.py 的 StopPlan 上;命令行开的局不能暂停)。"""
        return self._active and bool(getattr(self._stop, "paused", False))

    def on_pause(self) -> None:
        """刚暂停:叫醒正在等局面的调用,让它们马上带着暂停说明返回。"""
        with self._cond:
            self.pause_id += 1
            self._resumed = False
            self._cond.notify_all()

    def on_resume(self) -> None:
        with self._cond:
            self._resumed = True
            self.last_seen = time.time()
            self._cond.notify_all()

    def resume_note(self, turn: Turn) -> str:
        """继续后交出局面时加在前面的话;没暂停过返回空。"""
        with self._cond:
            resumed, self._resumed = self._resumed, False
            if turn.seq == self._held_turn:
                return ("【对局已继续】下面这个局面是暂停前截的图,暂停期间没有重新看;"
                        "有人动过游戏时,先单独用 recheck 看现在的画面。")
            return "【对局已继续】" if resumed else ""

    def wake(self) -> None:
        """停止对局时立刻唤醒正在等待外部 agent 回答的线程。"""
        with self._cond:
            self._cond.notify_all()

    def complete(self, system: str, messages: list[Message], tools: list[ToolSpec], *, model: str = "",
                 stop: threading.Event | None = None) -> LLMResponse:
        text, opening = new_content(messages)
        started = time.monotonic()
        held = getattr(self._stop, "held_s", 0.0)
        with self._cond:
            self.system = system
            self._seq += 1
            tail = []
            for message in reversed(messages):
                if message.role == "assistant":
                    break
                tail.append(message)
            images = [image for message in reversed(tail) for image in message.images] or self._images
            snapshot = next((m.snapshot for m in reversed(messages) if m.snapshot), "")
            if snapshot:
                self._snapshot = snapshot
            if images:
                self._images = images
            turn = self._turn = Turn(self._seq, text, opening, images, self._snapshot)
            self._reply = None
            self.last_seen = time.time()   # 从交出局面开始算 agent 多久没动静
            self._cond.notify_all()
            try:
                while self._reply is None:
                    if (self._stop is not None and self._stop.is_set()) or (stop is not None and stop.is_set()):
                        raise LLMStopped("对局已停止")
                    if self.paused:           # 暂停中不算 agent 没动静;这时程序就停在这里等
                        self._stop.hold_begin()
                        self._held_turn = turn.seq
                        self.last_seen = time.time()
                    elif getattr(self._stop, "held", False):
                        self._stop.hold_end()
                    if time.time() - self.last_seen > self.idle_seconds:
                        minutes = round(self.idle_seconds / 60)
                        reply: dict[str, Any] = {
                            "analysis": f"外部 agent 超过 {minutes} 分钟没有响应",
                            "actions": [{"type": "pause", "reason": f"外部 agent 超过 {minutes} 分钟没有响应"}]}
                        break
                    self._cond.wait(1.0)
                else:
                    reply = self._reply
            finally:
                if getattr(self._stop, "held", False):
                    self._stop.hold_end()
                if self._turn is turn:
                    self._turn = self._reply = None
        call = ToolCall(id=f"ext-{turn.seq}", name=tools[0].name if tools else "act", arguments=reply)
        return LLMResponse(tool_calls=[call], stop_reason="tool_use", model=model or self.agent_model or EXTERNAL,
                           latency_s=round(time.monotonic() - started - (getattr(self._stop, "held_s", 0.0) - held), 3))

    # ------------------------------------------------------------ MCP 一侧

    def take(self, timeout: float, *, told: int | None = None) -> Turn | None:
        """等一个待回答的局面。超时或没有进行中的对局时返回 None;同一个局面没回答前可以重复取。
        暂停中不交局面:told 不是这一次暂停(调用方还没告诉过 agent)时马上返回 None,是的话一直等到继续。"""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                self.last_seen = time.time()
                if self.paused:
                    if told != self.pause_id:
                        return None
                elif self._turn is not None and self._reply is None:
                    return self._turn
                left = deadline - time.monotonic()
                if not self._active or left <= 0:
                    return None
                self._cond.wait(min(left, 1.0))

    def answer(self, arguments: dict[str, Any], *, turn: int | None = None) -> bool:
        """交回当前局面的回答;没有等待回答的局面时返回 False。"""
        with self._cond:
            self.last_seen = time.time()
            if self._turn is None or self._reply is not None or self.paused:
                return False
            if turn is not None and turn != self._turn.seq:
                return False
            self._reply = arguments
            self._cond.notify_all()
            return True

    def snapshot(self) -> Turn:
        with self._cond:
            return Turn(self._seq, self._snapshot or "还没有观察到局面", True, list(self._images), self._snapshot)

    def claim(self, session: str) -> None:
        """记下最近调用工具的 agent 会话:对局进行中时只让它接着下(server/mcp.py 的 hook 工具)。"""
        with self._cond:
            if self._active and session:
                self.agent_session = session

    def status(self) -> dict[str, Any]:
        with self._cond:
            return {"active": self._active, "waiting": self._turn is not None and self._reply is None,
                    "turn": self._seq, "ended": self._ended, "listening": self.listening > 0,
                    "idle_s": round(time.time() - self.last_seen) if self.last_seen else None}


BRIDGE = ExternalBridge()

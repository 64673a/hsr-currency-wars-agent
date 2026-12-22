"""悬浮窗要显示什么:从对局目录读出来,整理成 View(纯数据,不碰窗口,任何平台都能测)。

数据和网页同源:meta.json(进行中、结果、暂停原因)、pending.json(问模型时流式收到的思考和判断)、
current.json(阶段、这一轮的决策和每个操作的进度、模型笔记,见 orchestrator/current.py)。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import proc
from ..jsonfile import read_dict
from ..orchestrator import current as current_file
from ..orchestrator import pending as pending_file

END_SHOW = 15.0       # 对局结束后结果再显示这么多秒
RECENT_DIRS = 5       # 只看最新的几个对局目录

SCREENS = {
    "home": "主页", "mode_select": "模式选择", "difficulty": "难度选择", "run_intro": "开局",
    "environment_choice": "投资环境", "prepare": "备战", "privilege_choice": "特权赋予卡", "battle": "战斗",
    "spotlight_choice": "主角光环", "supply": "补给", "tap_continue": "点击继续", "quit_dialog": "中断确认",
    "settlement": "结算", "battle_end": "战斗结束", "node_result": "节点结算", "deploy_confirm": "出战确认",
    "strategy_choice": "投资策略", "encounter_choice": "遭遇节点", "tea_break": "幕后茶歇", "rail_shop": "开拓商店",
    "black_market": "黑市商店", "ranger": "巡海游侠", "dance": "梦境交织", "garden": "奇兽花园", "hack": "骇入效果",
    "spotlight_replace": "替换光环", "spotlight_info": "光环详情", "reconnect": "断线重连", "disconnected": "连接中断",
    "empty_front": "前台无角色", "other": "其他界面",
}
RESULTS = {"settlement": "打到结算", "stopped": "已停止", "timeout": "超过时长上限", "max_steps": "超过步数上限",
           "pause": "已暂停", "interrupted": "已中断", "error": "出错"}


@dataclass
class ActionView:
    text: str            # 做完以后是程序回执,没做时是操作说明
    reason: str
    state: str           # pending / running / done / failed / skipped


@dataclass
class View:
    status: str                       # 状态行左边的文字
    tone: str                         # busy(进行中)/ pause / end / idle:状态圆点的颜色
    since: float | None = None        # 这个状态从什么时候开始(显示已用秒数);None 不显示
    where: str = ""                   # 节点和界面,如「1-9 · 备战」
    meta: str = ""                    # 第几步、回合几第几轮、模型
    stop_note: str = ""               # 预约的停止时机
    thinking: str = ""                # 流式思考(只在这一轮还没写出局势时显示)
    analysis: str = ""
    actions: list[ActionView] = field(default_factory=list)
    previous: bool = False            # 局势和操作是上一轮的(新一轮还没写出来)
    alternatives: list[str] = field(default_factory=list)
    notes: str = ""
    notes_step: int | None = None
    battle: bool = False              # 战斗中:默认只显示状态行


def live(meta: dict) -> bool:
    """进行中:还没写结束时间,而且开局时记下的进程还在(和网页的判断一样)。"""
    return not meta.get("ended_at") and proc.running(meta.get("pid"), meta.get("pid_started"))


def find_run(root: Path, now: float | None = None) -> tuple[Path, dict, bool] | None:
    """要显示的对局:(目录, meta, 是否进行中)。没有进行中的,看刚结束(END_SHOW 秒内)的;都没有返回 None。"""
    now = time.time() if now is None else now
    try:
        dirs = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True)[:RECENT_DIRS]
    except OSError:
        return None
    ended = None
    for d in dirs:
        path = d / "meta.json"
        meta = read_dict(path)
        if not meta:
            continue
        if live(meta):
            return d, meta, True
        if ended is None and meta.get("ended_at"):
            try:
                if now - path.stat().st_mtime <= END_SHOW:
                    ended = (d, meta, False)
            except OSError:
                pass
    return ended


def _where(node: str | None, screen: str | None) -> str:
    return " · ".join(x for x in (node, SCREENS.get(screen or "", screen or "")) if x)


def _meta_line(step, episode, turn, model) -> str:
    parts = [f"第 {step} 步" if step else "", f"回合 {episode} 第 {turn} 轮" if episode else "", model or ""]
    return " · ".join(p for p in parts if p)


def _actions(decision: dict) -> list[ActionView]:
    out = []
    for a in decision.get("actions") or []:
        state = a.get("state") or "pending"
        text = a.get("receipt") if state in ("done", "failed") and a.get("receipt") else a.get("text") or ""
        out.append(ActionView(text=text, reason=a.get("reason") or "", state=state))
    return out


def build(run_dir: Path, meta: dict, is_live: bool, *, stop_note: str = "", paused: str = "") -> View:
    """把一局此刻的状态整理成悬浮窗的内容。paused 是暂停时状态行上的字,没暂停为空。"""
    view = _build(run_dir, meta, is_live, stop_note)
    if is_live and paused:
        view.status, view.tone, view.since = paused, "pause", None
    return view


def _build(run_dir: Path, meta: dict, is_live: bool, stop_note: str) -> View:
    cur = current_file.read(run_dir / "current.json")
    decision = cur.get("decision") or {}
    view = View(status="", tone="busy", stop_note=stop_note if is_live else "",
                analysis=decision.get("analysis") or "", actions=_actions(decision),
                alternatives=list(decision.get("alternatives") or []),
                notes=cur.get("notes") or "", notes_step=cur.get("notes_step"),
                where=_where(cur.get("node"), cur.get("screen")),
                meta=_meta_line(decision.get("step"), decision.get("episode"), decision.get("turn"),
                                decision.get("model") or meta.get("model")))
    if not is_live:
        result = RESULTS.get(meta.get("result") or "", meta.get("result") or "已结束")
        outcome = meta.get("outcome")
        view.status = "对局结束:" + (f"{outcome}({result})" if outcome else result)
        view.tone = "end"
        if meta.get("result") == "pause" and (meta.get("safety_stop") or cur.get("reason")):
            view.status = "已暂停:" + (meta.get("safety_stop") or cur.get("reason"))
            view.tone = "pause"
        return view
    pending = pending_file.read(run_dir / "pending.json")
    phase = cur.get("phase")
    if pending is not None:
        view.since = pending.get("started")
        view.where = _where(pending.get("node"), pending.get("screen")) or view.where
        view.meta = _meta_line(pending.get("step"), pending.get("episode"), pending.get("turn"),
                               pending.get("model") or meta.get("model"))
        if pending.get("external"):
            view.status = "等外部 agent 回答"
        elif pending.get("acting"):
            view.status = "正在给出操作"
        elif pending.get("analysis") is not None:
            view.status = "正在写局势"
        elif pending.get("reasoning"):
            view.status = "正在思考"
        else:
            view.status = "等模型回复"
        if pending.get("analysis") is not None:   # 这一轮的局势开始写了:换成这一轮的,操作还没给出
            view.analysis = pending["analysis"]
            view.actions = []
            view.alternatives = [a for a in pending.get("alternatives") or [] if a]
        else:                                     # 还没写出局势:保留上一轮的,先显示思考
            view.previous = bool(view.analysis or view.actions)
            view.thinking = pending.get("reasoning") or ""
        return view
    view.since = cur.get("since")
    if phase == "battle":
        view.status, view.battle = "战斗中", True
    elif phase == "pause":
        view.status, view.tone = "已暂停:" + (cur.get("reason") or "等人处理"), "pause"
        view.since = None
    elif phase == "act" and any(a.state in ("pending", "running") for a in view.actions):
        view.status = "正在执行操作"
    elif phase == "decide":
        view.status = "等模型回复"
    else:
        view.status = "程序处理中"
    return view

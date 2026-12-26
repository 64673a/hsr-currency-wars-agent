"""对局记录(runs/ 目录)的读取,开局选项的保存,以及从网页启动 / 停止对局。"""

from __future__ import annotations

import json
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import proc
from ..config import ConfigStore
from ..jsonfile import read_dict
from ..llm.external import BRIDGE, EXTERNAL, AgentBook
from ..orchestrator import pending as pending_file
from ..orchestrator import play_lock
from ..orchestrator.stop_plan import StopPlan

RUN_ID = re.compile(r"^[\w.-]+$")
NODE = re.compile(r"[1-3]-\d{1,2}(?![\d%])")  # 战斗时节点号和进度会连在一起(如「1-30%」),这种不算


def _node_from_texts(texts: list[str]) -> str | None:
    """旧记录没有 node 字段:从「(x,y) 文字」里找顶部的节点号。"""
    for t in texts:
        m = re.match(r"\(([\d.]+),([\d.]+)\) (.*)", t)
        if m and float(m.group(2)) < 0.14 and float(m.group(1)) < 0.6:
            n = NODE.match(m.group(3))
            if n:
                return n.group(0)
    return None


def _node_key(node: str) -> tuple[int, int]:
    a, b = node.split("-")
    return int(a), int(b)


def _started(run_id: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", run_id)
    return f"{m[1]}-{m[2]}-{m[3]} {m[4]}:{m[5]}:{m[6]}" if m else ""


class RunStore:
    def __init__(self, root: Path):
        self.root = root
        self._cache: dict[str, tuple[tuple[float, int], dict[str, Any]]] = {}

    def dir(self, run_id: str) -> Path:
        if not RUN_ID.match(run_id) or not (self.root / run_id / "steps.jsonl").is_file():
            raise KeyError(run_id)
        return self.root / run_id

    def _records(self, d: Path):
        with (d / "steps.jsonl").open(encoding="utf-8") as f:
            for line in f:
                if line.startswith("{"):
                    try:
                        yield json.loads(line)
                    except json.JSONDecodeError:  # 正在写入的最后一行
                        continue

    def summary(self, d: Path) -> dict[str, Any]:
        stat = (d / "steps.jsonl").stat()
        key = (stat.st_mtime, stat.st_size)
        meta_path = d / "meta.json"
        meta = read_dict(meta_path)
        cached = self._cache.get(d.name)
        if cached and cached[0] == key:
            info = cached[1]
        else:
            steps, node, outcome, decisions, started = 0, None, None, 0, False
            for r in self._records(d):
                started = started or r.get("screen") in ("run_intro", "environment_choice", "prepare", "battle")
                steps = max(steps, r.get("step", 0))
                n = r.get("node") or _node_from_texts(r.get("texts", []))
                if n and (node is None or _node_key(n) > _node_key(node)):
                    node = n
                if r.get("decision"):
                    decisions += 1
                # 单场战斗输了也会显示「挑战失败」,只看开局之后的整局结算(开头可能是上一局留下的结算界面)
                if started and r.get("screen") == "settlement":
                    texts = " ".join(r.get("texts", []))
                    if "挑战失败" in texts:
                        outcome = "失败"
                    elif "挑战成功" in texts:
                        outcome = "通关"
            info = {"steps": steps, "node": node, "outcome": outcome, "decisions": decisions}
            self._cache[d.name] = (key, info)
        # 结算页的标题没认出(或在阵容总结页才停下)时,按对局结束时写进 meta.json 的胜负
        outcome = info["outcome"] or meta.get("outcome")
        live = self._live(meta) and not outcome
        profile = meta.get("profile") or (d.name.split("_", 1)[1] if "_" in d.name else "")
        return {"id": d.name, "profile": profile, "model": meta.get("model", ""), "effort": meta.get("effort"),
                "agent": meta.get("agent"), "guide": meta.get("guide"),
                "difficulty": meta.get("difficulty", ""), "started_at": meta.get("started_at") or _started(d.name),
                "ended_at": meta.get("ended_at"), "result": meta.get("result"), "live": live, **info,
                "outcome": outcome, "final": meta.get("final")}

    def list(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        dirs = [d for d in self.root.iterdir() if d.is_dir() and (d / "steps.jsonl").is_file()]
        return [self.summary(d) for d in sorted(dirs, key=lambda d: d.name, reverse=True)]

    @staticmethod
    def _live(meta: dict[str, Any]) -> bool:
        """进行中:还没写结束时间(打完、停止、出错都会写),而且开局时记下的进程还在。
        不看多久没写记录:一场战斗最长约 20 分钟不写记录,模型也可能想很久。没记进程的旧记录都不算进行中。"""
        return not meta.get("ended_at") and proc.running(meta.get("pid"), meta.get("pid_started"))

    def pending(self, run_id: str) -> dict[str, Any] | None:
        """模型决策中的那一步(流式收到的思考和判断);没有在决策、对局已结束或文件是崩溃留下的旧文件都返回 None。"""
        d = self.dir(run_id)
        data = pending_file.read(d / "pending.json")
        meta_path = d / "meta.json"
        if data is None or not meta_path.exists() or not self._live(read_dict(meta_path)):
            return None   # 进程崩溃留下的旧文件不算
        return {**data, "now": time.time()}   # 网页按服务端时间算已经想了多久(两台机器的钟可能差几秒)

    def steps(self, run_id: str, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        out = []
        for r in self._records(self.dir(run_id)):
            if r.get("step", 0) <= after:
                continue
            if "node" not in r:
                r["node"] = _node_from_texts(r.get("texts", []))
            out.append(r)
            if len(out) >= limit:
                break
        return out

    def delete(self, run_ids: list[str], *, keep: set[str] = frozenset()) -> dict[str, Any]:
        """删除对局记录目录。进行中的(以及 keep 里的,即网页正在跑的那局)不删。"""
        deleted, skipped = [], []
        for run_id in dict.fromkeys(run_ids):
            try:
                d = self.dir(run_id)
            except KeyError:
                skipped.append({"id": run_id, "reason": "不存在"})
                continue
            if run_id in keep or self.summary(d)["live"]:
                skipped.append({"id": run_id, "reason": "正在进行"})
                continue
            try:
                shutil.rmtree(d)
            except OSError as e:
                skipped.append({"id": run_id, "reason": f"删除失败:{e.strerror or e}"})
                continue
            self._cache.pop(run_id, None)
            deleted.append(run_id)
        return {"deleted": deleted, "skipped": skipped}

    def shot(self, run_id: str, name: str, *, folder: str = "shots") -> Path:
        d = self.dir(run_id)
        if folder not in ("shots", "vision"):
            raise KeyError(folder)
        target = (d / folder / name).resolve()
        if (d / folder).resolve() not in target.parents or not target.is_file():
            raise KeyError(name)
        return target


class StartPrefs:
    """网页开局表单上选的值(存在 data/start_prefs.json):网页点「开始」照着它填表,外部 agent 调 start_run 开局时
    沿用其中的客户端、录像和攻略(11.9)。只记用户改过的项,没改的跟着配置走。文件很小,每次都重新读,手改了也马上生效。"""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self) -> dict[str, Any]:
        with self._lock:
            return self._load()

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """只改给出的项;值为 None 的删掉(回到跟着配置走)。返回改完的全部选项。"""
        with self._lock:
            data = self._load()
            for key, value in patch.items():
                if value is None:
                    data.pop(key, None)
                else:
                    data[key] = value
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
            return data


def default_device_factory(client: str = "local") -> Callable[[], Any] | None:
    if sys.platform != "win32":
        return None

    def make():
        from ..device.windows import WindowsDevice

        return WindowsDevice(client=client)

    return make


class PlayController:
    """网页上的开始 / 停止。同一时间只跑一局。"""

    def __init__(self, store: ConfigStore, runs: RunStore,
                 device_factory: Callable[[], Any] | None | str = "default", *, agents: AgentBook | None = None,
                 on_device_ready: Callable[[str, Any], None] | None = None):
        self.store = store
        self.runs = runs
        self.agents = agents
        self._uses_default_device_factory = device_factory == "default"
        self.device_factory = default_device_factory() if self._uses_default_device_factory else device_factory
        self.on_device_ready = on_device_ready
        self._lock = threading.Lock()
        self._hotkey: str | None = None
        self._thread: threading.Thread | None = None
        self._runner = None   # 正在跑的那一局(Runner)
        self._stop = StopPlan()
        self._state: dict[str, Any] = {"run_id": None, "profile": None, "client": "local", "difficulty": None,
                                       "round": 0, "rounds": 0, "result": None, "outcome": None, "final": None,
                                       "error": None, "log": []}

    def _log(self, message: str) -> None:
        with self._lock:
            log = self._state["log"]
            log.append(time.strftime("[%H:%M:%S] ") + message)
            del log[:-50]

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def bind_agent(self, name: str) -> None:
        """外部 agent 的对局:记下是哪个 agent 在下(MCP 取局面时调用),把网页上给它填的模型和思考强度写进对局记录。"""
        if not BRIDGE.status()["active"] or BRIDGE.agent == name:
            return
        BRIDGE.agent = name
        self._apply_agent()

    def agent_updated(self, name: str) -> None:
        """网页上改了某个 agent 的模型和思考强度:正在下的就是它时,这一局的记录跟着改。"""
        if BRIDGE.status()["active"] and BRIDGE.agent == name:
            self._apply_agent()

    def _apply_agent(self) -> None:
        name = BRIDGE.agent
        if not name or self.agents is None:
            return
        info = self.agents.get(name)
        BRIDGE.agent_model = info["model"]
        runner = self._runner
        if runner is not None:
            runner.trace.meta(agent=name, model=info["model"], effort=info["effort"] or None)

    def lookup(self, what: str, query: str) -> str | None:
        """外部 agent 查资料(MCP 的 lookup 工具):交给正在跑的这一局;没有对局时返回 None。"""
        runner = self._runner
        return runner.lookup(what, query) if runner is not None else None

    def status(self) -> dict[str, Any]:
        with self._lock:
            state = {**self._state, "log": list(self._state["log"])}
        return {"available": self.device_factory is not None, "running": self.running, "hotkey": self._hotkey,
                "stopping": self.running and self._stop.is_set(),
                # 预约的停止时机(prepare / battle / plane,没有为 None)和给人看的一句
                "stop_mode": self._stop.mode if self.running and not self._stop.is_set() else None,
                "stop_note": self._stop.describe() if self.running else None,
                "paused": self.running and self._stop.paused,
                "agent": BRIDGE.status(), **state}

    def start(self, *, model: str | None = None, effort: str | None = None, difficulty: str | None = None,
              max_steps: int = 700, rounds: int = 1, guide: str | None = None, record: bool = False,
              resume: bool | None = None, client: str = "local") -> dict[str, Any]:
        """连续打 rounds 局(每局一个记录目录),中途可以停止。record 时每局各录一个 video.mp4。
        resume 是有未完成的对局时继续还是放弃并结算后开新局,不给用设置里的。"""
        from ..orchestrator.difficulty import HIGHEST, parse_target
        from ..orchestrator.loop import RunOptions
        from ..orchestrator.session import build_runner, find_guide, run_session

        if client not in ("local", "cloud"):
            raise ValueError("客户端只能是 local 或 cloud")
        factory = default_device_factory(client) if self._uses_default_device_factory else self.device_factory
        if factory is None:
            raise RuntimeError("只能在装有游戏的 Windows 上开始对局")
        if self.running:
            raise RuntimeError("已有对局在运行")
        if any(r["live"] for r in self.runs.list()):
            raise RuntimeError("已有对局在运行(可能是命令行启动的)")
        cfg = self.store.load()
        if difficulty:
            cfg = cfg.model_copy(update={"agent": cfg.agent.model_copy(update={"difficulty": difficulty})})
        if resume is not None:
            cfg = cfg.model_copy(update={"agent": cfg.agent.model_copy(update={"resume": resume})})
        if parse_target(cfg.agent.difficulty) is None:
            raise RuntimeError(f"难度「{cfg.agent.difficulty}」看不懂:写成 A8-1 这样的职级加层数,或「{HIGHEST}」")
        external = model == EXTERNAL
        if not external:
            cfg.endpoint(model) if model else cfg.role_endpoint("tactical")   # 模型配置有误时在这里就报错
        if guide:
            find_guide(guide)   # 攻略找不到时在这里就报错
        lease = play_lock.acquire()   # 命令行或另一份 cwagent 正在操作游戏时在这里就报错
        device = None
        try:
            device = factory()
            if client == "cloud":
                getattr(device, "window_handle")
            if self.on_device_ready is not None:
                self.on_device_ready(client, device)
        except BaseException:
            try:
                close = getattr(device, "close", None)
                if close:
                    close()
            finally:
                lease.release()
            raise
        if self._hotkey is None and sys.platform == "win32":
            from ..capture import windows as win

            # Ctrl+Alt+F12 被调试截图服务占着,agent 用自己的热键停止
            self._hotkey = win.register_hotkey(["ctrl+alt+f10", "ctrl+alt+f9", "ctrl+shift+f10"], self.stop) or ""
        self._stop = StopPlan()
        stop = self._stop
        if hasattr(device, "stop"):
            device.stop = stop   # 快捷键 / 停止按钮在下一个键鼠操作前就生效
        with self._lock:
            self._state.update(run_id=None, profile=None, client=client, difficulty=cfg.agent.difficulty, round=0,
                               rounds=rounds, result=None, outcome=None, final=None, error=None, log=[])

        def work() -> None:
            try:
                rounds_loop()
            finally:
                if external and BRIDGE.status()["active"]:   # 一般在对局停下时就通知过了(announce)
                    with self._lock:
                        BRIDGE.end(self._state["result"] or ("error" if self._state["error"] else "stopped"))
                close = getattr(device, "close", None)   # 拔掉虚拟手柄等
                try:
                    if close:
                        close()
                finally:
                    lease.release()

        def rounds_loop() -> None:
            for i in range(1, rounds + 1):
                if stop.is_set():
                    break
                runner = None
                try:
                    runner, run_dir = build_runner(cfg, device, model=model, effort=effort, guide=guide, log=self._log,
                                                   client=client)
                    with self._lock:
                        self._state.update(run_id=run_dir.name, profile=runner.brain.endpoint("default").name, round=i)
                    self._runner = runner      # MCP 的 lookup 工具按这一局的阵容查资料
                    if external:
                        self._apply_agent()    # 连打多局时,后面几局沿用同一个 agent
                    opts = RunOptions(max_steps=max_steps, max_minutes=cfg.agent.max_run_minutes, stop=stop)

                    def announce(result: str, done, last: bool = i == rounds) -> None:
                        """对局一停下就记结果、告诉外部 agent,不等收尾录像、写报表(那局录像合声音花了 2 分钟)。"""
                        with self._lock:
                            self._state.update(result=result, outcome=done.outcome, final=dict(done.final) or None)
                            if external and (last or result != "settlement"):   # 连打多局时最后一局才算结束
                                BRIDGE.end(result)

                    try:
                        result = run_session(runner, opts, record=record, log=self._log, on_result=announce)
                    finally:
                        self._runner = None
                    outcome, final, runner = runner.outcome, runner.final, None
                    with self._lock:
                        self._state.update(result=result, outcome=outcome, final=dict(final) or None)
                    if result not in ("settlement",):   # 停止、超时、暂停、步数用完都不再开下一局
                        break
                except Exception as e:  # noqa: BLE001 - 错误给网页看
                    with self._lock:
                        self._state["error"] = f"{type(e).__name__}: {e}"
                    if runner is not None:   # 记录目录建好了但没开始打:标记结束,否则会一直显示「进行中」
                        runner.trace.meta(result="error", ended_at=time.strftime("%Y-%m-%d %H:%M:%S"))
                    break

        if external:
            BRIDGE.begin(stop)   # 在线程启动前就绪,start_run 紧接着就要等局面
        self._thread = threading.Thread(target=work, name="play", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            lease.release()
            raise
        time.sleep(0.2)   # 让状态里先有本局的 run_id
        return self.status()

    def stop(self, mode: str = "now") -> dict[str, Any]:
        """now 立即停止;prepare / battle / plane 预约在出战前、本场结算后、本面首领结算后停;cancel 取消预约。
        时机不认识、对局已经在停止时还要改预约,抛 ValueError。"""
        if mode != "now" and not self.running:
            raise ValueError("现在没有对局")
        self._stop.schedule(mode)
        if mode == "now":
            BRIDGE.wake()
        return self.status()

    def pause(self) -> dict[str, Any]:
        """暂停:和停止一样在下一个键鼠操作前就生效;模型正在想的那一轮让它答完、先不执行。
        没有对局、已经在停止时抛 ValueError。"""
        if not self.running:
            raise ValueError("现在没有对局")
        if not self._stop.paused:
            self._stop.pause()
            BRIDGE.on_pause()
        return self.status()

    def resume(self) -> dict[str, Any]:
        if not self.running:
            raise ValueError("现在没有对局")
        if self._stop.paused:
            self._stop.resume()
            BRIDGE.on_resume()
        return self.status()

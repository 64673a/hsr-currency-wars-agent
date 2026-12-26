"""外部 agent 接入的 MCP 端点(/mcp,Streamable HTTP)。设计见 docs/TECH_DESIGN.md 8.2。

用户自己的 agent 工具(DSH、Claude Code、Codex、Antigravity 等)连上来,通过这几个工具下棋:rules 读规则,start_run / wait 取局面,
act 交回答。局面和回答经过 llm/external.py 的信箱,对局编排和 API 模式完全一样。
"""

from __future__ import annotations

import ipaddress
import json
import copy
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from contextvars import ContextVar
from functools import partial
from typing import Any

import anyio
from mcp.server import Server, ServerRequestContext
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    ImageContent,
    Tool,
)
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import __version__, paths
from ..brain.screen_agent import ACT_TOOL, LOOKUP_TOOL, ActInput, invalid_text, load_rules, system_prompt
from ..llm.base import ImageInput
from pydantic import ValidationError
from ..config import ConfigError
from ..llm.external import BRIDGE, EXTERNAL, AgentBook, Turn, agent_name
from ..orchestrator.screens import final_text
from .runs import PlayController, StartPrefs

DEFAULT_WAIT = 50     # 低于常见客户端 60 秒的默认工具超时;地址上带 ?wait=秒数 可以调大
MAX_WAIT = 3600
# 长等待时每隔这么久报一次进度(MCP progress):调用方据此知道调用还活着,Claude Code 默认 5 分钟没动静就中止 HTTP 调用
PROGRESS_EVERY = 30.0
LONG_WAIT = 300       # 一次能等这么久的客户端,暂停时让它挂着一个 wait 等继续;更短的每次返回都要调用一次模型,不挂
_CTX: ContextVar[ServerRequestContext | None] = ContextVar("cwagent_mcp_ctx", default=None)
_AGENT: ContextVar[str] = ContextVar("cwagent_mcp_agent", default="")

INSTRUCTIONS = """本服务让你自主游玩《崩坏:星穹铁道》的「货币战争」。程序负责截图、识别界面和执行操作,只在需要判断时把局面交给你。
1. 先调用 rules 读玩法和操作说明;上下文被压缩后再读一次。
2. 调用 start_run 开始对局;对局已经在网页上开始时调用 wait。
3. 拿到局面后自己判断,调用 act 提交分析和操作。act 执行完会返回结果和下一个局面,接着判断。
4. wait 和 act 会一直等到下一个需要判断的局面(战斗可能要几分钟)。返回「还在等待」时直接再调用 wait,不要停下来问用户;
   调用被客户端转到后台时,不要再调用本服务的工具,结束这一轮,结果会自己送回来。
5. 一直下到返回「对局结束」为止。新回合只追加新增事实和经历;压缩上下文或接手时调用 snapshot 恢复完整档案。
6. 图片就是当前观察。按截图标号操作,act 的 turn 填本次局面的轮次,避免重复提交旧操作。
7. 每次返回只有上次之后新增或变化的内容,之前给过的不再重复:每一段都要完整阅读,不要截取、过滤或只看其中一部分。
   rules 的最后一行是「{RULES_END}」,没看到这一行说明内容被截断了,要重新完整读取。
8. 用户要你暂停时调用 pause_run,要你继续时调用 continue_run。用户也可以在网页上暂停和继续:
   返回「对局已暂停」时不要再调用 act,按返回里的说明做;用户没说继续就不要自己继续。"""
RULES_END = "(规则全文到此结束)"
INSTRUCTIONS = INSTRUCTIONS.replace("{RULES_END}", RULES_END)

KEEP_PLAYING = "货币战争对局还在进行,不要停下:调用 wait 取下一个局面,一直下到返回「对局结束」。用户要求停下时先调用 stop_run。"

RESULTS = {"settlement": "打完了(到了结算界面)", "pause": "暂停了,需要人处理", "stopped": "已停止",
           "timeout": "超过了对局时长上限", "max_steps": "步数用完了", "interrupted": "有人接管了键鼠", "error": "出错了"}

_EMPTY: dict[str, Any] = {"type": "object", "properties": {}}
# wait / act / stop_run 可选带上这一局的编号:对局换了(网页或别的会话开了新局)时不会把新局当成自己的(设计文档 8.2)
_RUN_ID = {"type": "string", "description": "这一局的对局编号(start_run 和每个新回合开头给出);填了以后,对局换成别的局时不会被当成你的"}
TOOLS = [
    Tool(name="rules", description="读取玩法、规则和操作说明。开始前读一次,上下文被压缩后再读。", input_schema=_EMPTY),
    Tool(name="start_run", description="开始一局对局,等到第一个需要你判断的局面后返回它。",
         input_schema={"type": "object", "properties": {
             "difficulty": {"type": "string", "description": "难度:如 A8-1(职级加层数),或「最高职级」;还没解锁时按最高职级开局。不填用设置里的"}}}),
    Tool(name="wait", description="等下一个需要你判断的局面并返回它。返回「还在等待」时再调用一次。",
         input_schema={"type": "object", "properties": {"run_id": _RUN_ID}}),
    Tool(name="act", description=ACT_TOOL.description + "执行完后返回执行结果和下一个需要判断的局面。",
         input_schema=ACT_TOOL.parameters),
    Tool(name="lookup", description=LOOKUP_TOOL.description, input_schema=LOOKUP_TOOL.parameters),
    Tool(name="status", description="查看对局状态。", input_schema=_EMPTY),
    Tool(name="snapshot", description="读取完整档案及最近截图,用于接手或上下文压缩后恢复,不执行游戏操作。", input_schema=_EMPTY),
    Tool(name="observe", description="只截图并标号,用于连通性与读图测试;不开始对局、不发送键鼠。", input_schema=_EMPTY),
    Tool(name="stop_run", description="停止当前对局。默认立即停止;用户要求打完这场或这个位面再停时可以预约。",
         input_schema={"type": "object", "properties": {
             "mode": {"type": "string", "enum": ["now", "prepare", "battle", "plane", "cancel"],
                      "description": "now 立即(默认);prepare 下次出战前;battle 本场结算后;plane 本面首领结算后;cancel 取消预约"},
             "run_id": _RUN_ID}}),
    Tool(name="pause_run", description="暂停当前对局,马上不再操作游戏。用户要求暂停时使用。",
         input_schema={"type": "object", "properties": {"run_id": _RUN_ID}}),
    Tool(name="continue_run", description="继续暂停的对局(在网页上暂停的也可以),返回下一个需要你判断的局面。只在用户要求继续时使用。",
         input_schema={"type": "object", "properties": {"run_id": _RUN_ID}}),
    Tool(name="hook", description="供外部 agent 插件的 hook 调用,不要直接调用。",
         input_schema={"type": "object", "properties": {
             "event": {"type": "string", "enum": ["tool", "stop"]}, "session": {"type": "string"}},
             "required": ["event"]}),
]
TOOLS[3].input_schema = copy.deepcopy(ACT_TOOL.parameters)
TOOLS[3].input_schema["properties"]["turn"] = {"type": "integer", "description": "本次局面的轮次"}
TOOLS[3].input_schema["properties"]["run_id"] = _RUN_ID


class Observation(str):
    def __new__(cls, text: str, images: list[ImageInput] | None = None):
        obj = super().__new__(cls, text)
        obj.images = images or []
        return obj


class ToolError(Exception):
    pass


def _host_ok(host: str) -> bool:
    name = host[1:host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0]
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class HostGuard:
    """只接受 Host 为 IP 地址或 localhost 的请求:DNS 重绑定的网页用的是域名,会被挡住。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            host = dict(scope["headers"]).get(b"host", b"").decode("latin-1")
            if not _host_ok(host):
                await PlainTextResponse("请用 IP 地址或 localhost 访问", status_code=421)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _wait_seconds(ctx: ServerRequestContext) -> float:
    request = ctx.request
    try:
        value = float(request.query_params.get("wait", DEFAULT_WAIT)) if request is not None else DEFAULT_WAIT
    except (AttributeError, ValueError):
        value = DEFAULT_WAIT
    return min(max(value, 1.0), MAX_WAIT)


def _agent(ctx: ServerRequestContext) -> str:
    """连接地址里的 agent 参数(各接入的配置里写好,如 ?agent=codex),用来区分是哪个 agent 在下。"""
    request = ctx.request
    try:
        return agent_name(request.query_params.get("agent") if request is not None else None)
    except AttributeError:
        return agent_name(None)


def _turn_text(turn: Turn, run_id: str | None = None) -> str:
    head = f"第 {turn.seq} 轮" + (" · 新回合" if turn.opening else "") + (f" · 对局 {run_id}" if turn.opening and run_id else "")
    return Observation(f"【{head}】\n{turn.text}", turn.images)


def _paused_text(wait: float, *, again: bool = False) -> str:
    """暂停时交给 agent 的说明。服务不能主动给 agent 发消息,网页上点「继续」要靠一个还在等的 wait 告诉它。"""
    if again:
        head = "【对局仍在暂停】还没有人点继续。"
    else:
        head = ("【对局已暂停】程序不再操作游戏,现在不要调用 act。没交回答的局面还在,继续后会重新给你;"
                "已经交了、还没做完的操作停在那里,继续后接着做。")
    if wait >= LONG_WAIT:
        return head + ("\n再调用一次 wait 挂着等:用户在网页上点「继续」后,它会带着局面返回,这期间不用做别的。"
                       "用户在对话里让你继续时调用 continue_run;用户没说就不要自己继续。")
    return head + ("\n停下来告诉用户对局已暂停,不要反复调用 wait。用户在对话里让你继续时调用 continue_run;"
                   "用户在网页上点了「继续」的话,请用户在对话里说一声,你再调用 wait。")


def _rules_text(prefs: StartPrefs | None = None) -> str:
    if BRIDGE.system:
        return BRIDGE.system
    from ..config import ConfigStore
    from ..memory import MemoryStore
    from ..orchestrator.session import find_guide, load_guides

    cfg = ConfigStore().load()
    rules = load_rules(paths.root() / "knowledge" / "rules.md")
    memories = [m for m, _ in MemoryStore().all()] if cfg.agent.use_memories else []
    guides = load_guides() if cfg.agent.use_guides else None
    assigned = None
    saved = prefs.get() if prefs is not None else {}
    guide_key = saved.get("guide") if isinstance(saved.get("guide"), str) else None
    if guide_key:
        try:
            assigned = find_guide(guide_key, guides)
        except ConfigError:
            assigned = None
    return system_prompt(rules, memories, guides, assigned)[0]


class Tools:
    def __init__(self, player: PlayController, prefs: StartPrefs | None = None):
        self.player = player
        self.prefs = prefs
        self.waiting = 0      # 正在等局面的 wait / act / start_run 调用数
        self._continues = 0   # continue_run 调用过几次:之前挂着的 wait 据此知道局面由它返回了
        self._rules_seen = False
        self._rules_guide: str | None = None

    def _saved_options(self) -> dict[str, Any]:
        """网页开局表单上存的录像、攻略和继续上一局。录不录、按不按攻略、续不续存档由维护者在网页上定,不交给 agent 的模型,
        所以 start_run 没有这几个参数。
        网页上给 API 模型选的模型、思考强度不套用(这局固定是外部 agent);局数不用(外部 agent 的局只打一局);
        难度照旧:start_run 的参数优先,不填用设置里的。"""
        saved = self.prefs.get() if self.prefs is not None else {}
        guide = saved.get("guide") if isinstance(saved.get("guide"), str) else None
        if guide:
            from ..orchestrator.session import find_guide

            try:
                find_guide(guide)
            except ConfigError:
                guide = None   # 重新同步后没有这篇了:网页上这时也显示「不指定」,不因此开不了局
        resume = saved.get("resume") if isinstance(saved.get("resume"), bool) else None   # 没改过:跟着设置走
        client = saved.get("client") if saved.get("client") in ("local", "cloud") else "local"
        return {"record": saved.get("record") is True, "guide": guide or None, "resume": resume, "client": client}

    def _idle(self) -> str:
        st = self.player.status()
        agent = st["agent"]
        if agent["active"]:
            return "【还在等待】游戏正在进行(战斗、动画或程序在处理),还没有需要你判断的局面。调用 wait 继续等。"
        if st["running"] and st["profile"] != EXTERNAL:
            return f"当前对局用的是模型档案「{st['profile'] or '?'}」,不归你控制。"
        # 对局结束后线程还要写记录、生成报表,这段时间 running 还是真;原来这时回「不归你控制」(2026-11-19 那局结尾)
        if agent["ended"]:
            result = agent["ended"]
            final = st.get("final") or {}
            if result == "settlement" and final:
                # 对局一停就报(不等录像收尾):胜负、打到哪、剩余小队生命、对局评价
                difficulty = f"(难度 {st['difficulty']})" if st.get("difficulty") else ""
                lines = [f"【对局结束】{final_text(final)}{difficulty}。游戏停在整局结算后的页面,下一局开局时程序会先翻过去回到首页。"]
            else:
                outcome = f"{st['outcome']}," if st.get("outcome") else ""
                lines = [f"【对局结束】{outcome}{RESULTS.get(result, result)}。"]
            if st["error"]:
                lines.append(f"错误:{st['error']}")
            if st["log"]:
                lines.append("最后的记录:\n" + "\n".join(st["log"][-3:]))
            lines.append("这一局已经结束,停下来向用户汇报;用户要求再打时才调用 start_run。")
            return "\n".join(lines)
        if st["running"]:
            return "【还在等待】对局在收尾,调用 wait 等结果。"
        return "现在没有对局。调用 start_run 开始。"

    async def _take(self, wait: float) -> str:
        """等到下一个局面,最多 wait 秒。分段等,段与段之间报进度(调用方没要进度时什么也不发)。
        等待期间不调用模型:战斗打几分钟,原来 Claude Code 每 100 秒回一次「还在等待」,2026-11-19 那局 wait 调了 29 次,
        每次都要重读三四十万上下文(报告 P1-5)。"""
        ctx = _CTX.get()
        if _AGENT.get():
            self.player.bind_agent(_AGENT.get())
        deadline = anyio.current_time() + wait
        told, continues = BRIDGE.told_id, self._continues   # 已经告诉过 agent 的那次暂停:挂着等到继续
        self.waiting += 1
        BRIDGE.listening += 1
        try:
            while True:
                left = deadline - anyio.current_time()
                turn = await anyio.to_thread.run_sync(
                    partial(BRIDGE.take, min(left, PROGRESS_EVERY), told=told), abandon_on_cancel=True)
                if continues != self._continues:
                    return "【对局已继续】局面由 continue_run 返回,这次 wait 不用处理。"
                if turn:
                    note = BRIDGE.resume_note(turn)
                    text = _turn_text(turn, self._run_id())
                    return Observation(f"{note}\n{text}", turn.images) if note else text
                paused = BRIDGE.paused
                if paused and BRIDGE.pause_id != told:
                    BRIDGE.told_id = BRIDGE.pause_id
                    return _paused_text(wait)
                left = deadline - anyio.current_time()
                if left <= 0 or not BRIDGE.status()["active"]:
                    return _paused_text(wait, again=True) if paused else self._idle()
                if ctx is not None:
                    with suppress(Exception):   # 进度只是保活,发不出去不影响等待
                        await ctx.session.report_progress(
                            round(wait - left), wait, "对局已暂停,等继续" if paused else "战斗或动画进行中,等下一个局面")
        finally:
            self.waiting -= 1
            BRIDGE.listening -= 1

    async def rules(self, args: dict[str, Any], wait: float) -> str:
        # 结束标记:agent 工具会截断过长的工具返回(2026-11-30 Codex 的那两局删掉了规则中间的经验目录和经济规则),
        # 模型看不到这一行就知道没读全
        out = _rules_text(self.prefs).rstrip() + "\n\n" + RULES_END
        self._rules_seen = True
        self._rules_guide = self._saved_options()["guide"] if not BRIDGE.status()["active"] else None
        BRIDGE.record_call("rules", chars=len(out))
        return out

    async def start_run(self, args: dict[str, Any], wait: float) -> str:
        if BRIDGE.status()["active"]:
            result = await self._take(wait)
            return Observation("对局已经在进行。\n\n" + result, getattr(result, "images", []))
        difficulty = args.get("difficulty") or None
        opts = self._saved_options()
        note = ""
        if self._rules_seen and opts["guide"] != self._rules_guide:
            want = opts["guide"] or "不指定"
            prev = self._rules_guide or "不指定"
            note = f"(注意:本局指定攻略为「{want}」,与之前调用 rules 时的「{prev}」不同;请以当前状态里的攻略为准,或重新调用 rules。)\n\n"
        try:
            await anyio.to_thread.run_sync(
                lambda: self.player.start(model=EXTERNAL, difficulty=difficulty, **opts))
        except (RuntimeError, ConfigError) as e:
            raise ToolError(f"没能开始对局:{e}") from None
        result = await self._take(wait)
        run_id = self._run_id()
        head = f"对局已开始(对局 {run_id})。" if run_id else "对局已开始。"
        return Observation(head + "\n\n" + note + result, getattr(result, "images", []))

    def _run_id(self) -> str | None:
        status = getattr(self.player, "status", None)
        return status().get("run_id") if status else None

    def _other_run(self, args: dict[str, Any]) -> str | None:
        """调用方带了 run_id、但现在的对局不是那一局(网页或别的会话开了新局):返回说明,不让它接着下。"""
        mine = str(args.get("run_id") or "").strip()
        current = self._run_id()
        if not mine or not current or mine == current:
            return None
        return (f"【对局已更换】你在下的对局 {mine} 已经结束,现在进行的是 {current},不是你开的那一局。"
                "不要接着操作,停下来向用户汇报;用户要你接手时再不带 run_id 调用 wait。")

    async def wait(self, args: dict[str, Any], wait: float) -> str:
        other = self._other_run(args)
        if other:
            return other
        return await self._take(wait)

    async def act(self, args: dict[str, Any], wait: float) -> str:
        other = self._other_run(args)
        if other:
            raise ToolError(other)
        payload = {k: v for k, v in args.items() if k not in ("turn", "run_id")}
        try:
            ActInput.model_validate(payload)
        except ValidationError as e:
            raise ToolError("act 参数不对,没有执行:" + invalid_text(e, payload) + "。改正后用同一个 turn 再调用 act。") from None
        if BRIDGE.paused:
            BRIDGE.told_id = BRIDGE.pause_id
            return "这次的操作没有执行。" + _paused_text(wait)
        if not BRIDGE.answer(payload, turn=args.get("turn")):
            raise ToolError("现在没有等你回答的局面(可能已经回答过)。调用 wait 看最新局面。")
        return await self._take(wait)

    async def lookup(self, args: dict[str, Any], wait: float) -> str:
        what, query = str(args.get("what") or ""), str(args.get("query") or "")
        out = self.player.lookup(what, query)
        if out is None:
            raise ToolError("现在没有在进行的对局,查资料要在对局里用")
        BRIDGE.record_call("lookup", chars=len(out), what=what, query=query)
        return out

    async def snapshot(self, args: dict[str, Any], wait: float) -> str:
        out = _turn_text(BRIDGE.snapshot(), self._run_id())
        BRIDGE.record_call("snapshot", chars=len(out))
        return out

    async def observe(self, args: dict[str, Any], wait: float) -> str:
        from ..vision.annotate import annotate, legend
        from ..vision.ocr import Ocr
        from ..orchestrator.screens import classify

        if self.player.running:
            raise ToolError("对局正在运行,请调用 snapshot 查看最近的局面")
        if self.player.device_factory is None:
            raise ToolError("只能在装有游戏的 Windows 上截图")

        def grab():
            device = self.player.device_factory()
            try:
                frame = device.grab()
                boxes = Ocr()(frame.image)
                screen = classify(boxes)
                from ..vision.shop import shop_state
                picture, marks = annotate(frame.image, boxes, screen=screen, shop_open=shop_state(boxes) is True)
                return Observation(f"只读截图;程序判断界面:{screen}\n" + legend(marks), [picture])
            finally:
                close = getattr(device, "close", None)
                if close:
                    close()
        try:
            return await anyio.to_thread.run_sync(grab)
        except Exception as e:
            raise ToolError(f"只读截图失败:{e}") from None

    async def status(self, args: dict[str, Any], wait: float) -> str:
        st = self.player.status()
        keys = ("running", "stopping", "paused", "profile", "difficulty", "run_id", "result", "error", "agent")
        return json.dumps({k: st.get(k) for k in keys} | {"log": st["log"][-5:]}, ensure_ascii=False, indent=1)

    async def hook(self, args: dict[str, Any], wait: float) -> str:
        """外部 agent 插件(Claude Code、Antigravity 等)的 hook,返回 hook 输出(JSON)。
        tool:agent 调用了本服务的工具,记下它的会话;stop:agent 想停下,对局还在进行、且就是它在下时让它接着下。
        连续续行的次数由客户端或 hook 自己限制(调用过工具就重新计数),卡住时不会无限循环。"""
        session = str(args.get("session") or "")
        if args.get("event") == "tool":
            BRIDGE.claim(session)
        elif self.waiting or BRIDGE.paused:
            # 还有 wait / act 在等局面(Claude Code 把超过 2 分钟的调用转到了后台):结果会作为任务通知送回来,
            # 这时让模型停下,不催它再调 wait,免得两个调用抢同一个局面。暂停中也让它停下
            return "{}"
        elif args.get("event") == "stop" and session and BRIDGE.status()["active"] and BRIDGE.agent_session == session:
            return json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": KEEP_PLAYING}},
                              ensure_ascii=False)
        return "{}"

    async def stop_run(self, args: dict[str, Any], wait: float) -> str:
        if not self.player.running:
            return "现在没有对局。"
        other = self._other_run(args)
        if other:
            return "没有停止:" + other
        mode = args.get("mode") or "now"
        try:
            status = self.player.stop(mode)
        except ValueError as e:
            return f"没有改停止时机:{e}"
        if mode == "now":
            return "已请求停止,当前操作做完后停下。"
        if mode == "cancel":
            return "已取消停止预约,对局继续。"
        return f"{status.get('stop_note') or '已预约停止'}。对局继续,照常调用 wait / act,到点后返回「对局结束」。"


    async def pause_run(self, args: dict[str, Any], wait: float) -> str:
        other = self._other_run(args)
        if other:
            return "没有暂停:" + other
        try:
            self.player.pause()
        except ValueError as e:
            return f"没有暂停:{e}"
        BRIDGE.told_id = BRIDGE.pause_id
        return _paused_text(wait)

    async def continue_run(self, args: dict[str, Any], wait: float) -> str:
        other = self._other_run(args)
        if other:
            return "没有继续:" + other
        if not self.player.status().get("paused"):
            return "对局没有在暂停。" + ("调用 wait 取下一个局面。" if self.player.running else "")
        self._continues += 1
        try:
            self.player.resume()
        except ValueError as e:
            return f"没有继续:{e}"
        return await self._take(wait)


def create_mcp(player: PlayController, agents: AgentBook | None = None,
               prefs: StartPrefs | None = None) -> tuple[ASGIApp, Callable[[], AbstractAsyncContextManager[None]]]:
    """返回 /mcp 的 ASGI 应用,以及要在宿主应用 lifespan 里进入的上下文。
    agents 记下连上来过的 agent,网页上给它们填模型和思考强度;prefs 是网页开局表单存下的选项,start_run 沿用其中的客户端、录像和攻略。"""
    tools = Tools(player, prefs)
    handlers: dict[str, Callable[[dict[str, Any], float], Awaitable[str]]] = {
        t.name: getattr(tools, t.name) for t in TOOLS}

    async def list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        if agents is not None:   # agent 工具启动时就会列工具:还没下棋网页上就能先填好
            agents.seen(_agent(ctx))
        return ListToolsResult(tools=TOOLS)

    async def call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        handler = handlers.get(params.name)
        agent = _agent(ctx)
        if agents is not None and params.name != "hook":   # hook 是插件替 agent 调的,有的不带地址参数
            agents.seen(agent)
        try:
            if handler is None:
                raise ToolError(f"没有工具 {params.name}")
            token, agent_token = _CTX.set(ctx), _AGENT.set(agent)
            try:
                text = await handler(dict(params.arguments or {}), _wait_seconds(ctx))
            finally:
                _CTX.reset(token)
                _AGENT.reset(agent_token)
        except ToolError as e:
            return CallToolResult(content=[TextContent(type="text", text=str(e))], is_error=True)
        content = [TextContent(type="text", text=str(text))]
        content += [ImageContent(type="image", data=i.data, mime_type=i.media_type) for i in getattr(text, "images", [])]
        return CallToolResult(content=content)

    server = Server("cwagent", version=__version__, title="货币战争 agent", instructions=INSTRUCTIONS,
                    on_list_tools=list_tools, on_call_tool=call_tool)
    # 无状态:serve 重启后 agent 不用重新握手;Host 检查由 HostGuard 做
    manager = StreamableHTTPSessionManager(
        app=server, stateless=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    return HostGuard(StreamableHTTPASGIApp(manager)), manager.run

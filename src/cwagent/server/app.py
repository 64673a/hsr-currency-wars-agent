"""后端接口(FastAPI)。设计见 docs/TECH_DESIGN.md 10.1。

提供:状态、对局控制与记录、实时画面信令、知识库浏览与同步、厂商与模型档案管理、运行参数、记忆、外部 agent 接入(/mcp)。前端构建产物(web/dist)由这里托管。
"""

from __future__ import annotations

import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.routing import Route

from .. import __version__, paths, update
from ..config import (
    AgentSettings,
    ConfigError,
    ConfigStore,
    Effort,
    KnowledgeSettings,
    ModelProfile,
    OcrSettings,
    OverlaySettings,
    ProviderConfig,
    Roles,
    ServerSettings,
    mask_key,
)
from ..knowledge import KIND_NAMES, KINDS, KnowledgeDB
from ..knowledge.guides import GuideAdvisor
from ..knowledge.pool import GuidePool, GuidePoolError, read_cards
from ..llm.external import AgentBook
from ..memory import Cues, Memory, MemoryError, MemoryStore, format_for_prompt, recall
from ..stream import LiveStream
from ..vision.adapters import list_adapters
from ..vision.adapters import pick as pick_adapter
from ..vision.ocr import Ocr, directml_available, sample_frame
from ..vision.ocr import configure as ocr_configure
from .jobs import Job
from .mcp import create_mcp
from .pi_config import read_pi_config, summary_effort_label, summary_model_label, write_pi_config
from .runs import PlayController, RunStore, StartPrefs

# 知识库类别 -> 模板图标目录
ICON_DIRS = {"roles": "roles", "traits": "traits", "equipment": "equipment", "augments": "augments",
             "portals": "portals", "spotlights": "spotlights"}


class ProviderOut(BaseModel):
    name: str
    format: str
    base_url: str
    api_key: str           # 掩码
    opencode_go: bool | None
    has_key: bool
    extra_headers: dict[str, str]
    anthropic_version: str
    models: list[str]      # 使用该厂商的模型档案名


class SettingsIn(BaseModel):
    roles: Roles | None = None
    agent: AgentSettings | None = None
    server: ServerSettings | None = None
    knowledge: KnowledgeSettings | None = None
    ocr: OcrSettings | None = None
    overlay: OverlaySettings | None = None


class StopBody(BaseModel):
    mode: Literal["now", "prepare", "battle", "plane", "cancel"] = "now"


class SyncIn(BaseModel):
    max_lineups: int | None = None
    templates: bool = True


class StatusIn(BaseModel):
    status: str


class PlayIn(BaseModel):
    model: str | None = None
    effort: Effort | None = None   # 不填用档案的设置
    difficulty: str | None = None
    max_steps: int = 700
    rounds: int = Field(1, ge=1, le=50)
    guide: str | None = Field(None, max_length=200)   # 按这篇攻略打(id);不填由模型自己查
    record: bool = False   # 每局录像,存在对局目录的 video.mp4
    resume: bool | None = None   # 有未完成的对局时继续它;False 先放弃并结算再开新局;不填用设置里的


class StartPrefsIn(BaseModel):
    """开局表单的值(网页上的取值,如思考强度 profile 表示用档案的设置);只改给出的项,给 null 的删掉。"""
    model: str | None = Field(None, max_length=100)
    effort: str | None = Field(None, max_length=40)
    difficulty: str | None = Field(None, max_length=40)
    rounds: int | None = Field(None, ge=1, le=50)
    guide: str | None = Field(None, max_length=200)   # 空字符串表示不指定
    record: bool | None = None
    resume: bool | None = None


class ExternalAgentIn(BaseModel):
    model: str = Field("", max_length=100)
    effort: str = Field("", max_length=40)


class PiConfigIn(BaseModel):
    executor_model: str | None = Field(None, max_length=120)
    executor_thinking: str | None = Field(None, max_length=20)
    advisor_model: str | None = Field(None, max_length=120)
    advisor_thinking: str | None = Field(None, max_length=20)
    advisor_roles: list[str] | None = None
    advisor_on_demand: bool | None = None
    auto_continue: bool | None = None


class RunsDeleteIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


class GuidePickIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)
    pick: str | None = None          # pool 入池 / out 排除;null 撤掉本机的勾选
    note: str | None = Field(None, max_length=200)


class PreviewIn(BaseModel):
    entities: list[str] = []
    texts: list[str] = []
    nodes: list[str] = []
    screen: str | None = None
    layer: str | None = None
    include_draft: bool = False


def _bad(e: Exception, status: int = 400) -> HTTPException:
    return HTTPException(status_code=status, detail=str(e))


def create_app(*, config_store: ConfigStore | None = None, knowledge_path: Path | None = None,
               memory_store: MemoryStore | None = None, templates_dir: Path | None = None,
               web_dist: Path | None = None, sync_fn: Callable[..., Any] | None = None,
               runs_dir: Path | None = None, device_factory: Callable[[], Any] | None | str = "default",
               live: LiveStream | None = None, agents_file: Path | None = None,
               prefs_file: Path | None = None, github_transport: httpx.BaseTransport | None = None,
               updater: Callable[..., dict] | None = None, auto_check: bool = False,
               guide_pool: GuidePool | None = None, overlay: bool = False) -> FastAPI:
    """updater:源码版一键更新(默认 update.apply_git);auto_check:启动后在后台检查一次更新(cwagent serve 打开);
    overlay:跑游戏内悬浮窗(cwagent serve 打开,只在 Windows 上起作用)。
    服务退出的方法由 cwagent serve 放在 app.state.shutdown。"""
    store = config_store or ConfigStore()
    kdb = KnowledgeDB(knowledge_path or paths.knowledge_db())
    memories = memory_store or MemoryStore()
    try:   # 和公共文件一样的本机副本会盖住公共记忆以后的修改(拉取了导出的记忆之后就是这种)
        memories.prune_local()
    except Exception:  # noqa: BLE001 - 本机库读不了不影响启动,用到记忆时再报
        pass
    pool = guide_pool or GuidePool()
    try:   # 攻略池同理:拉取了导出的勾选之后,本机那份就多余了
        pool.prune_local()
    except Exception:  # noqa: BLE001
        pass
    tpl_dir = templates_dir or paths.templates_dir()
    dist = web_dist or paths.web_dist()
    sync_job = Job("knowledge-sync")
    runs = RunStore(runs_dir or paths.runs_dir())
    agents = AgentBook(agents_file or paths.data_dir() / "external_agents.json")
    player = PlayController(store, runs, device_factory, agents=agents)
    prefs = StartPrefs(prefs_file or paths.data_dir() / "start_prefs.json")
    if sync_fn is None:
        from ..knowledge.sync import sync as sync_fn  # noqa: PLW0127

    mcp_app, mcp_running = create_mcp(player, agents, prefs)
    overlay_service = None
    if overlay:
        from ..overlay.service import OverlayService

        try:
            overlay_settings = store.load().overlay
        except (ConfigError, ValueError):
            overlay_settings = OverlaySettings()
        overlay_service = OverlayService(runs.root, overlay_settings, status=player.status)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if overlay_service is not None:
            overlay_service.start()
        try:
            async with mcp_running():
                yield
        finally:
            if overlay_service is not None:
                overlay_service.stop()

    app = FastAPI(title="货币战争 agent", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json",
                  lifespan=lifespan)
    # 外部 agent 接入(11.9);要排在最后的网页兜底路由前面
    app.router.routes.append(Route("/mcp", endpoint=mcp_app))

    def load_config():
        try:
            return store.load()
        except (ConfigError, ValueError) as e:
            raise HTTPException(500, f"config.yaml 有误:{e}") from None

    try:   # 网页的只读截图等不经过对局的识别也按配置选设备
        _cfg = store.load()
        ocr_configure(_cfg.ocr.device, _cfg.ocr.adapter)
    except (ConfigError, ValueError):
        pass

    # ------------------------------------------------------------ 状态

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        cfg = load_config()
        return {**update.info(), "knowledge": kdb.meta(), "sync": {"running": sync_job.status()["running"]},
                "providers": len(cfg.providers), "models": len(cfg.models), "run": player.status(),
                "update": dict(last_check) or None}

    # ------------------------------------------------------------ 版本和更新

    last_check: dict[str, Any] = {}   # 最近一次检查更新的结论,侧栏据此提示
    update_job = Job("update")

    def check_update() -> dict[str, Any]:
        result = update.check(transport=github_transport)
        last_check.clear()
        last_check.update({k: result.get(k) for k in ("state", "latest", "behind")})
        return result

    if auto_check:
        def first_check() -> None:
            time.sleep(20)   # 不和启动时的网页下载、驱动安装抢
            try:
                check_update()
            except Exception:  # noqa: BLE001 - 连不上就等用户手动检查
                pass

        threading.Thread(target=first_check, name="update-check", daemon=True).start()

    @app.get("/api/version/latest")
    def version_latest() -> dict[str, Any]:
        try:
            return check_update()
        except RuntimeError as e:
            raise HTTPException(502, str(e)) from None

    def stop_play() -> None:
        if player.status().get("running"):
            player.stop()
            deadline = time.monotonic() + 20
            while player.status().get("running") and time.monotonic() < deadline:
                time.sleep(0.5)

    def shutdown() -> None:
        fn = getattr(app.state, "shutdown", None)
        if fn is not None:
            fn()

    @app.get("/api/update")
    def update_status() -> dict[str, Any]:
        return update_job.status()

    @app.post("/api/update", status_code=202)
    def update_start() -> dict[str, Any]:
        if not paths.is_git_checkout():
            raise HTTPException(409, "便携版请到发布页下载新版本")
        apply = updater or update.apply_git
        if not update_job.start(lambda progress: apply(progress, stop_play=stop_play, shutdown=shutdown)):
            raise HTTPException(409, "正在更新")
        return update_job.status()

    # ------------------------------------------------------------ 对局

    @app.get("/api/play")
    def play_status() -> dict[str, Any]:
        return player.status()

    @app.post("/api/play/start")
    def play_start(body: PlayIn) -> dict[str, Any]:
        try:
            return player.start(model=body.model, effort=body.effort, difficulty=body.difficulty,
                                max_steps=body.max_steps, rounds=body.rounds, guide=body.guide, record=body.record,
                                resume=body.resume)
        except (RuntimeError, ConfigError) as e:
            raise _bad(e, 409) from None

    @app.get("/api/play/prefs")
    def play_prefs() -> dict[str, Any]:
        """开局表单上次改过的值;外部 agent 用 start_run 开局时也按其中的录像和攻略(11.9)。"""
        return prefs.get()

    @app.patch("/api/play/prefs")
    def play_prefs_update(body: StartPrefsIn) -> dict[str, Any]:
        return prefs.update(body.model_dump(exclude_unset=True))

    @app.get("/api/guides")
    def guide_options() -> list[dict[str, Any]]:
        """开局可以指定的攻略,编号和模型看到的一致。"""
        if not kdb.exists():
            return []
        return [{"id": g.id, "code": g.code, "title": g.title, "carries": g.carries, "traits": g.traits}
                for g in GuideAdvisor(kdb.path, pool).guides]

    def pool_cards_all() -> list[dict[str, Any]]:
        import sqlite3

        con = sqlite3.connect(f"file:{kdb.path}?mode=ro", uri=True)
        try:
            return read_cards(con)
        finally:
            con.close()

    @app.get("/api/guide-pool")
    def guide_pool_list() -> dict[str, Any]:
        """攻略审阅:同步来的全部攻略和各自的状态(入池 / 待审 / 排除)。"""
        if not kdb.exists():
            return {"items": [], "fallback": False, "synced": False}
        try:
            return {**pool.review(pool_cards_all()), "synced": True}
        except GuidePoolError as e:
            raise _bad(e, 422) from None

    @app.post("/api/guide-pool")
    def guide_pool_pick(body: GuidePickIn) -> dict[str, Any]:
        """本机勾选:入池、排除,或撤掉本机的勾选回到公共表的结果。"""
        try:
            pool.set_local(body.ids, body.pick, body.note)
        except GuidePoolError as e:
            raise _bad(e) from None
        return guide_pool_list()

    @app.get("/api/guide-pool/local")
    def guide_pool_local() -> list[dict[str, Any]]:
        """本机勾选(cwagent guides export --from 从这里取)。"""
        info = {c["id"]: c for c in pool_cards_all()} if kdb.exists() else {}
        return [{"id": gid, **v, "carry": "、".join((info.get(gid) or {}).get("carries") or []),
                 "title": (info.get(gid) or {}).get("title", "")} for gid, v in pool.local().items()]

    @app.post("/api/play/stop")
    def play_stop(body: StopBody | None = None) -> dict[str, Any]:
        """立即停止;或预约出战前(prepare)、本场结算后(battle)、本面首领结算后(plane)停,cancel 取消预约。"""
        try:
            return player.stop(body.mode if body else "now")
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/play/pause")
    def play_pause() -> dict[str, Any]:
        try:
            return player.pause()
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/play/resume")
    def play_resume() -> dict[str, Any]:
        try:
            return player.resume()
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    # ------------------------------------------------------------ 外部 agent 用的模型和思考强度(用户填)

    @app.get("/api/external-agents")
    def external_agents() -> list[dict[str, str]]:
        return agents.list()

    @app.put("/api/external-agents/{name}")
    def external_agent_update(name: str, body: ExternalAgentIn) -> dict[str, str]:
        try:
            out = agents.set(name, body.model.strip(), body.effort.strip())
        except KeyError:
            raise HTTPException(404, f"没有连上来过的 agent:{name}") from None
        player.agent_updated(name)
        return out

    @app.get("/api/pi/config")
    def pi_config_get() -> dict[str, Any]:
        return read_pi_config()

    @app.put("/api/pi/config")
    def pi_config_update(body: PiConfigIn) -> dict[str, Any]:
        try:
            out = write_pi_config(
                executor_model=body.executor_model,
                executor_thinking=body.executor_thinking,
                advisor_model=body.advisor_model,
                advisor_thinking=body.advisor_thinking,
                advisor_roles=body.advisor_roles,
                advisor_on_demand=body.advisor_on_demand,
                auto_continue=body.auto_continue,
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        advisor_active = bool(out["advisor_model"] and (out["advisor_roles"] or out["advisor_on_demand"]))
        label = summary_model_label(out["executor_model"], out["advisor_model"], advisor_active=advisor_active)
        effort = summary_effort_label(
            out["executor_thinking"],
            out["advisor_model"],
            out["advisor_thinking"],
            advisor_active=advisor_active,
        )
        # Pi 尚未连上 MCP 前在网页端预配模型时,先建档再写入,避免首次连上后把模型覆盖回空串
        agents.seen("pi")
        agents.set("pi", label, effort)
        player.agent_updated("pi")
        return out

    # ------------------------------------------------------------ 实时画面(WebRTC,WHEP 信令转发给本机的 MediaMTX)

    @app.get("/api/live")
    def live_status() -> dict[str, Any]:
        if live is None:
            return {"available": False, "reason": "没有启动实时画面服务", "encoder": None}
        return live.status()

    @app.post("/api/live/whep", status_code=201)
    async def live_offer(request: Request) -> Response:
        if live is None or not live.running():
            raise HTTPException(503, "实时画面不可用")
        result = await live.offer((await request.body()).decode())
        if result.status != 201:
            raise HTTPException(result.status, result.error)
        headers = {"Location": f"/api/live/whep/{result.session}"} if result.session else {}
        return Response(result.answer, status_code=201, media_type="application/sdp", headers=headers)

    @app.delete("/api/live/whep/{session}", status_code=204)
    async def live_close(session: str) -> None:
        if live is not None:
            await live.close(session)

    @app.get("/api/runs")
    def run_list() -> list[dict[str, Any]]:
        return runs.list()

    @app.post("/api/runs/delete")
    def run_delete(body: RunsDeleteIn) -> dict[str, Any]:
        current = player.status()
        keep = {current["run_id"]} if current["running"] and current["run_id"] else set()
        return runs.delete(body.ids, keep=keep)

    @app.get("/api/runs/{run_id}")
    def run_get(run_id: str) -> dict[str, Any]:
        try:
            return runs.summary(runs.dir(run_id))
        except KeyError:
            raise HTTPException(404, f"对局 {run_id} 不存在") from None

    @app.get("/api/runs/{run_id}/steps")
    def run_steps(run_id: str, after: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=2000)) -> list[dict[str, Any]]:
        try:
            return runs.steps(run_id, after=after, limit=limit)
        except KeyError:
            raise HTTPException(404, f"对局 {run_id} 不存在") from None

    @app.get("/api/runs/{run_id}/pending")
    def run_pending(run_id: str) -> dict[str, Any]:
        """模型决策中的那一步;没有在决策时返回空对象。"""
        try:
            return runs.pending(run_id) or {}
        except KeyError:
            raise HTTPException(404, f"对局 {run_id} 不存在") from None

    @app.get("/api/runs/{run_id}/shots/{name}")
    def run_shot(run_id: str, name: str) -> FileResponse:
        try:
            return FileResponse(runs.shot(run_id, name), headers={"Cache-Control": "max-age=86400"})
        except KeyError:
            raise HTTPException(404, "截图不存在") from None

    # ------------------------------------------------------------ 知识库
    @app.get("/api/runs/{run_id}/vision/{name}")
    def run_vision(run_id: str, name: str) -> FileResponse:
        try:
            return FileResponse(runs.shot(run_id, name, folder="vision"), headers={"Cache-Control": "max-age=86400"})
        except KeyError:
            raise HTTPException(404, "模型输入截图不存在") from None

    def icon_url(kind: str, entry_id: str, remote: str = "") -> str:
        folder = ICON_DIRS.get(kind)
        if folder and (tpl_dir / folder / f"{entry_id}.png").exists():
            return f"/templates/{folder}/{entry_id}.png"
        return remote

    @app.get("/api/knowledge/meta")
    def knowledge_meta() -> dict[str, Any]:
        return {"meta": kdb.meta(), "kinds": [{"kind": k, "name": KIND_NAMES[k]} for k in KINDS]}

    @app.get("/api/knowledge/sync")
    def knowledge_sync_status() -> dict[str, Any]:
        return sync_job.status()

    @app.post("/api/knowledge/sync", status_code=202)
    def knowledge_sync(body: SyncIn | None = None) -> dict[str, Any]:
        body = body or SyncIn()
        settings = load_config().knowledge
        max_lineups = settings.max_lineups if body.max_lineups is None else body.max_lineups

        def run(progress):
            return sync_fn(max_lineups=max_lineups, interval=settings.request_interval,
                           templates=body.templates, progress=progress, pool=pool, memories=memories,
                           transport=github_transport)

        if not sync_job.start(run):
            raise HTTPException(409, "同步正在进行中")
        return sync_job.status()

    @app.get("/api/knowledge/{kind}")
    def knowledge_list(kind: str, q: str = "", limit: int = Query(100, ge=1, le=1000),
                       offset: int = Query(0, ge=0)) -> dict[str, Any]:
        if kind not in KINDS:
            raise HTTPException(404, f"没有这类条目:{kind}")
        if not kdb.exists():
            return {"total": 0, "items": [], "synced": False}
        total, items = kdb.list(kind, q=q, limit=limit, offset=offset)
        for item in items:
            # 本机没下载模板图标时用官方图片地址
            item["icon"] = icon_url(kind, item["id"]) or (kdb.get(kind, item["id"]) or {}).get("icon", "")
        return {"total": total, "items": items, "synced": True}

    @app.get("/api/knowledge/{kind}/{entry_id}")
    def knowledge_get(kind: str, entry_id: str) -> dict[str, Any]:
        if kind not in KINDS:
            raise HTTPException(404, f"没有这类条目:{kind}")
        if not kdb.exists():
            raise HTTPException(404, "知识库还没有同步")
        data = kdb.get(kind, entry_id)
        if data is None:
            raise HTTPException(404, f"{KIND_NAMES[kind]} {entry_id} 不存在")
        data["icon"] = icon_url(kind, entry_id, data.get("icon", ""))
        return data

    # ------------------------------------------------------------ 厂商

    def provider_out(p: ProviderConfig, cfg) -> ProviderOut:
        return ProviderOut(name=p.name, format=p.format, base_url=p.base_url, api_key=mask_key(p.api_key),
                           opencode_go=p.opencode_go,
                           has_key=bool(p.api_key), extra_headers=p.extra_headers,
                           anthropic_version=p.anthropic_version,
                           models=[m.name for m in cfg.models if m.provider == p.name])

    @app.get("/api/providers")
    def providers() -> list[ProviderOut]:
        cfg = load_config()
        return [provider_out(p, cfg) for p in cfg.providers]

    @app.post("/api/providers", status_code=201)
    def provider_create(body: ProviderConfig) -> ProviderOut:
        try:
            store.upsert_provider(body)
        except ConfigError as e:
            raise _bad(e) from None
        cfg = load_config()
        return provider_out(cfg.provider(body.name), cfg)

    @app.put("/api/providers/{name}")
    def provider_update(name: str, body: ProviderConfig) -> ProviderOut:
        try:
            store.upsert_provider(body, original_name=name)
        except ConfigError as e:
            raise _bad(e, 404 if "不存在" in str(e) else 400) from None
        cfg = load_config()
        return provider_out(cfg.provider(body.name), cfg)

    @app.delete("/api/providers/{name}", status_code=204)
    def provider_delete(name: str) -> None:
        try:
            store.delete_provider(name)
        except ConfigError as e:
            raise _bad(e, 404 if "不存在" in str(e) else 400) from None

    @app.get("/api/providers/{name}/models")
    def provider_models(name: str) -> list[dict[str, Any]]:
        from ..llm import LLMError, list_models

        provider = load_config().provider(name)
        if provider is None:
            raise HTTPException(404, f"厂商 {name} 不存在")
        try:
            return [m.model_dump() for m in list_models(provider)]
        except LLMError as e:
            raise HTTPException(502, f"拉取模型列表失败:{e}") from None

    # ------------------------------------------------------------ 模型档案

    @app.get("/api/models")
    def models() -> list[ModelProfile]:
        return load_config().models

    @app.post("/api/models", status_code=201)
    def model_create(body: ModelProfile) -> ModelProfile:
        try:
            return store.upsert_model(body)
        except ConfigError as e:
            raise _bad(e) from None

    @app.put("/api/models/{name}")
    def model_update(name: str, body: ModelProfile) -> ModelProfile:
        try:
            return store.upsert_model(body, original_name=name)
        except ConfigError as e:
            raise _bad(e, 404 if f"模型档案 {name} 不存在" in str(e) else 400) from None

    @app.delete("/api/models/{name}", status_code=204)
    def model_delete(name: str) -> None:
        try:
            store.delete_model(name)
        except ConfigError as e:
            raise _bad(e, 404) from None

    @app.post("/api/models/{name}/test")
    def model_test(name: str) -> dict[str, Any]:
        from ..llm import check_profile

        try:
            endpoint = load_config().endpoint(name)
        except ConfigError as e:
            raise _bad(e, 404) from None
        return check_profile(endpoint)

    # ------------------------------------------------------------ 运行参数

    def settings_out(cfg) -> dict[str, Any]:
        return {"roles": cfg.roles, "agent": cfg.agent, "server": cfg.server, "knowledge": cfg.knowledge,
                "ocr": cfg.ocr, "overlay": cfg.overlay}

    @app.get("/api/config")
    def config_get() -> dict[str, Any]:
        return settings_out(load_config())

    @app.put("/api/config")
    def config_put(body: SettingsIn) -> dict[str, Any]:
        try:
            cfg = store.update_settings(roles=body.roles, agent=body.agent, server=body.server,
                                        knowledge=body.knowledge, ocr=body.ocr, overlay=body.overlay)
        except ConfigError as e:
            raise _bad(e) from None
        ocr_configure(cfg.ocr.device, cfg.ocr.adapter)
        if overlay_service is not None:
            overlay_service.apply(cfg.overlay)
        return settings_out(cfg)

    # ------------------------------------------------------------ 游戏内悬浮窗

    @app.get("/api/overlay")
    def overlay_status() -> dict[str, Any]:
        if overlay_service is None:
            return {"available": False, "running": False}
        return overlay_service.info()

    @app.get("/api/overlay/preview.png")
    def overlay_preview(opacity: float = Query(0.9, ge=0.5, le=1.0),
                        size: float = Query(1.0, ge=0.8, le=1.5)) -> Response:
        """按设置画一张悬浮窗(1080p 下的大小):最近一局有记录就画它此刻的样子,没有就画示例。"""
        from io import BytesIO

        from ..jsonfile import read_dict
        from ..overlay.render import Style, render
        from ..overlay.service import sample_view
        from ..overlay.state import build

        view = None
        for summary in runs.list()[:5]:
            d = runs.root / summary["id"]
            if (d / "current.json").is_file():
                view = build(d, read_dict(d / "meta.json"), bool(summary["live"]))
                if view.analysis or view.notes:
                    break
                view = None
        out = render(view or sample_view(), Style(scale=size, opacity=opacity,
                                                  footer="Ctrl+Alt+F10 停止 · Ctrl+Alt+H 切换"),
                     max_height=round(950 * size))
        buf = BytesIO()
        out.image.save(buf, "PNG")
        return Response(buf.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------ 文字识别

    @app.get("/api/ocr")
    def ocr_info() -> dict[str, Any]:
        """可选的显卡(能用 DirectML 时才有)和自动会选哪块。"""
        adapters = list_adapters() if directml_available() else []
        auto = pick_adapter(adapters, None)
        return {"adapters": [{"name": a.name, "memory_mb": a.memory_mb} for a in adapters],
                "auto": auto.name if auto else None}

    @app.post("/api/ocr/test")
    def ocr_test(body: OcrSettings) -> dict[str, Any]:
        """按给的设置识别一张 1920x1080 的测试画面:实际用的设备、初始化用时、整屏一次的用时。"""
        started = time.perf_counter()
        ocr = Ocr(device=body.device, adapter=body.adapter)
        backend = ocr.backend
        init_s = time.perf_counter() - started
        frame = sample_frame()
        ocr(frame)
        times = []
        for _ in range(3):
            t = time.perf_counter()
            ocr(frame)
            times.append(time.perf_counter() - t)
        return {"backend": backend, "ms": round(sorted(times)[1] * 1000), "init_s": round(init_s, 1)}

    # ------------------------------------------------------------ 记忆

    def memory_out(m: Memory, where: str) -> dict[str, Any]:
        return {**m.model_dump(mode="json"), "origin": where}

    @app.get("/api/memories")
    def memory_list(status: str | None = None) -> list[dict[str, Any]]:
        return [memory_out(m, w) for m, w in memories.all() if status is None or m.status == status]

    def memory_in(body: dict[str, Any]) -> Memory:
        body = {k: v for k, v in body.items() if k != "origin"}  # 前端会把读到的条目原样提交回来
        try:
            return Memory.model_validate(body)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/api/memories", status_code=201)
    def memory_create(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return memory_out(memories.add(memory_in(body)), "本机")
        except MemoryError as e:
            raise _bad(e) from None

    @app.put("/api/memories/{memory_id}")
    def memory_update(memory_id: str, body: dict[str, Any]) -> dict[str, Any]:
        old = memories.get(memory_id)
        if old is None:
            raise HTTPException(404, f"记忆 {memory_id} 不存在")
        memory = memory_in(body)
        if memory.id != memory_id:
            raise HTTPException(400, "不能修改记忆的 id")
        if old.triggers.planes and "planes" not in (body.get("triggers") or {}):
            memory = memory.model_copy(update={"triggers": memory.triggers.model_copy(
                update={"planes": list(old.triggers.planes)})})
        return memory_out(memories.save(memory), "本机")

    @app.post("/api/memories/{memory_id}/status")
    def memory_status(memory_id: str, body: StatusIn) -> dict[str, Any]:
        if body.status not in ("draft", "approved", "rejected", "archived"):
            raise HTTPException(400, f"未知状态:{body.status}")
        try:
            return memory_out(memories.set_status(memory_id, body.status), "本机")
        except MemoryError as e:
            raise _bad(e, 404) from None

    @app.post("/api/memories/preview")
    def memory_preview(body: PreviewIn) -> dict[str, Any]:
        cues = Cues(entities=set(body.entities), texts=body.texts, nodes=set(body.nodes), screen=body.screen,
                    layer=body.layer)
        hits = recall([m for m, _ in memories.all()], cues, include_draft=body.include_draft)
        return {"items": [{"id": r.memory.id, "title": r.memory.title, "score": r.score, "reasons": r.reasons}
                          for r in hits],
                "prompt": format_for_prompt(hits)}

    # ------------------------------------------------------------ 静态文件

    tpl_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/templates", StaticFiles(directory=tpl_dir), name="templates")

    @app.get("/api/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str) -> None:
        raise HTTPException(404, f"没有这个接口:/api/{rest}")

    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets", check_dir=False), name="assets")

        @app.get("/{rest:path}", include_in_schema=False)
        def spa(rest: str) -> FileResponse:
            target = (dist / rest).resolve()
            if rest and target.is_file() and dist.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")
    else:
        @app.get("/", include_in_schema=False)
        def no_frontend() -> dict[str, str]:
            return {"message": "前端还没有构建:cd web && npm install && npm run build。接口文档见 /api/docs"}

    return app

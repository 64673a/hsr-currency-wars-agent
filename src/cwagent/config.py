"""config.yaml 的读写。字段含义见 docs/TECH_DESIGN.md 8.1。

两层结构:
- providers(厂商 / 接口):接口格式 + 地址 + key,只填一次,可从接口拉取可用模型列表;
- models(模型档案):选一个厂商 + 一个模型 id,再加上该模型自己的参数(思考强度等)。
同一厂商可以建多个模型档案,用来对比不同模型或不同参数。
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import paths

DEFAULT_ANTHROPIC_VERSION = "2026-10-21"
ApiFormat = Literal["openai", "responses", "anthropic"]   # openai 是 Chat Completions,responses 是 OpenAI Responses
# 思考强度:none 关闭思考,其余由厂商决定实际档位(DeepSeek 把 medium / xhigh 当 high;OpenAI 没有 max,Claude 不能关思考)。
# 不设置(None)时不发送,用厂商默认。请求里怎么写由 llm/ 下各格式自己处理
Effort = Literal["none", "low", "medium", "high", "xhigh", "max"]
EFFORTS: tuple[str, ...] = Effort.__args__


def _check_name(v: str) -> str:
    v = v.strip()
    if not v or any(c in v for c in "/\\?#"):
        raise ValueError("名称不能为空,也不能包含 / \\ ? #")
    return v


class ProviderConfig(BaseModel):
    """一个接口提供方:格式 + 地址 + key。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    format: ApiFormat
    base_url: str = Field(min_length=1)
    api_key: str = ""
    opencode_go: bool | None = None   # 未设置时按官方 URL 识别
    extra_headers: dict[str, str] = Field(default_factory=dict)
    anthropic_version: str = DEFAULT_ANTHROPIC_VERSION   # 仅 anthropic 格式使用

    _name = field_validator("name")(classmethod(lambda cls, v: _check_name(v)))

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v.startswith(("http://", "https://")):
            raise ValueError("base_url 必须以 http:// 或 https:// 开头")
        return v


class ModelProfile(BaseModel):
    """一个模型档案:厂商 + 模型 id + 透传参数。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    max_tokens: int | None = Field(default=None, ge=1)
    extra_body: dict[str, Any] = Field(default_factory=dict)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    reasoning_effort: Effort | None = None
    tool_mode: Literal["native", "json"] = "native"
    timeout_seconds: float = Field(default=300, gt=0)
    extra_prompt: str = Field(default="", max_length=4000)   # 接在系统提示词末尾(如要 DeepSeek 用中文思考)

    _name = field_validator("name")(classmethod(lambda cls, v: _check_name(v)))

    @model_validator(mode="before")
    @classmethod
    def _effort_from_extra_body(cls, data: Any) -> Any:
        """旧档案把思考强度写在 extra_body 里(reasoning_effort、output_config.effort、thinking 关闭),搬到 reasoning_effort。
        thinking 开关留在 extra_body:DeepSeek 的 thinking 优先于 reasoning_effort,发请求时按思考强度改它。"""
        if not isinstance(data, dict) or data.get("reasoning_effort") or not isinstance(data.get("extra_body"), dict):
            return data
        extra = dict(data["extra_body"])
        output = extra.get("output_config")
        effort = extra.get("reasoning_effort")
        if effort in EFFORTS:
            del extra["reasoning_effort"]
        elif isinstance(output, dict) and output.get("effort") in EFFORTS:
            effort = output["effort"]
            rest = {k: v for k, v in output.items() if k != "effort"}
            if rest:
                extra["output_config"] = rest
            else:
                del extra["output_config"]
        elif isinstance(extra.get("thinking"), dict) and extra["thinking"].get("type") == "disabled":
            effort = "none"
        else:
            return data
        return {**data, "reasoning_effort": effort, "extra_body": extra}


class ModelEndpoint(BaseModel):
    """厂商与模型档案合并后的完整调用参数,LLM 接入层只认这个。"""

    name: str
    format: ApiFormat | Literal["external"]   # external:交给通过 MCP 连上来的 agent(11.9)
    base_url: str = ""
    api_key: str = ""
    opencode_go: bool | None = None
    model: str = ""
    max_tokens: int | None = None
    extra_body: dict[str, Any] = Field(default_factory=dict)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    reasoning_effort: Effort | None = None
    tool_mode: Literal["native", "json"] = "native"
    timeout_seconds: float = 300
    anthropic_version: str = DEFAULT_ANTHROPIC_VERSION
    extra_prompt: str = ""
    session_id: str = Field(default_factory=lambda: str(uuid4()), exclude=True)

    @classmethod
    def of(cls, provider: ProviderConfig, profile: ModelProfile) -> "ModelEndpoint":
        return cls(
            name=profile.name, format=provider.format, base_url=provider.base_url,
            api_key=provider.api_key, model=profile.model, max_tokens=profile.max_tokens,
            opencode_go=provider.opencode_go,
            extra_body=profile.extra_body,
            extra_headers={**provider.extra_headers, **profile.extra_headers},
            reasoning_effort=profile.reasoning_effort,
            tool_mode=profile.tool_mode, timeout_seconds=profile.timeout_seconds,
            anthropic_version=provider.anthropic_version, extra_prompt=profile.extra_prompt,
        )

    def with_prompt(self, system: str) -> str:
        """系统提示词接上档案追加的提示词。追加的内容整局不变,接在末尾不影响前面的缓存。"""
        extra = self.extra_prompt.strip()
        return f"{system}\n\n{extra}" if extra else system


class Roles(BaseModel):
    """各决策层使用的模型档案名;为空时使用第一个模型档案。"""

    tactical: str | None = None
    strategic: str | None = None
    chooser: str | None = None
    review: str | None = None
    navigator: str | None = None   # 没见过的界面、难度选择等找路的界面,可配便宜、少思考的模型


class AgentSettings(BaseModel):
    difficulty: str = "A8-1"   # 标准博弈的目标难度:职级分组-组内层数(如 A8-1),或「最高职级」;还没解锁时用最高职级
    resume: bool = True        # 有未完成的标准博弈对局时继续它;关掉时先放弃并结算,再按设置开新局
    trailblazer_name: str = ""   # 开拓者在游戏里显示的名字(玩家自己取的;商店、补给、角色详情里显示的是它)
    use_guides: bool = True
    use_memories: bool = True
    # 不含单独那一轮出战(2026-12-06 统计 6 局打到三位面的 127 个备战回合:非免费轮次均值 2.30、p90=4、p95=5、复杂首领备战 6 轮;
    # 留 2~3 轮余量给连合装备和 D 牌中途停下,同时仍能拦住卡死循环)
    max_tactical_calls_per_stage: int = Field(default=8, ge=1, le=20)
    max_run_minutes: int = Field(default=120, ge=1)


class OcrSettings(BaseModel):
    """文字识别用的设备(网页设置里选)。"""

    device: Literal["gpu", "cpu"] = "gpu"            # gpu:用显卡(DirectML),不可用时退回 CPU
    adapter: str | None = None   # 用哪块显卡(名字;编号在不同会话里不一样);不填或找不到时选专用显存最大的


class ServerSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8770, ge=1, le=65535)


class KnowledgeSettings(BaseModel):
    max_lineups: int = Field(default=300, ge=0, le=2000)
    request_interval: float = Field(default=1.0, ge=1.0)


class StreamSettings(BaseModel):
    """网页上的实时画面(WebRTC 推流)。"""

    enabled: bool = True
    fps: int = Field(default=60, ge=10, le=120)
    bitrate_mbps: float = Field(default=20, ge=0.5, le=100)
    encoder: Literal["auto", "h264_nvenc", "h264_amf", "libx264"] = "auto"
    udp_port: int = Field(default=8189, ge=1, le=65535)
    hosts: list[str] = Field(default_factory=list)   # 对外通告的地址;留空时用本机各网卡的地址


class OverlaySettings(BaseModel):
    """游戏内悬浮窗(overlay/):在游戏窗口上或旁边显示模型的局势、操作和理由、笔记。"""

    enabled: bool = False
    position: Literal["auto", "beside", "inside"] = "auto"   # 自动:旁边放得下就贴旁边,否则叠进游戏
    opacity: float = Field(default=0.9, ge=0.5, le=1.0)      # 叠进游戏时底色的不透明度;贴在旁边时不透明
    size: float = Field(default=1.0, ge=0.8, le=1.5)         # 面板大小(1080p 下宽 560、正文 15px 的倍数)
    battle_compact: bool = True                              # 战斗中只留状态行


class AppConfig(BaseModel):
    providers: list[ProviderConfig] = Field(default_factory=list)
    models: list[ModelProfile] = Field(default_factory=list)
    roles: Roles = Field(default_factory=Roles)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    ocr: OcrSettings = Field(default_factory=OcrSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    knowledge: KnowledgeSettings = Field(default_factory=KnowledgeSettings)
    stream: StreamSettings = Field(default_factory=StreamSettings)
    overlay: OverlaySettings = Field(default_factory=OverlaySettings)

    def provider(self, name: str) -> ProviderConfig | None:
        return next((p for p in self.providers if p.name == name), None)

    def model(self, name: str) -> ModelProfile | None:
        return next((m for m in self.models if m.name == name), None)

    def endpoint(self, name: str) -> ModelEndpoint:
        profile = self.model(name)
        if profile is None:
            raise ConfigError(f"模型档案 {name} 不存在")
        provider = self.provider(profile.provider)
        if provider is None:
            raise ConfigError(f"模型档案 {name} 引用的厂商 {profile.provider} 不存在")
        return ModelEndpoint.of(provider, profile)

    def role_endpoint(self, role: str) -> ModelEndpoint:
        name = getattr(self.roles, role) or (self.models[0].name if self.models else None)
        if name is None:
            raise ConfigError("还没有配置任何模型档案")
        return self.endpoint(name)


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:4]}…{key[-4:]}"


class ConfigError(ValueError):
    pass


class ConfigStore:
    """线程安全地读写 config.yaml。文件不存在时使用默认值,第一次保存时创建。"""

    def __init__(self, path: Path | None = None):
        self.path = path or paths.config_file()
        self._lock = threading.RLock()

    def load(self) -> AppConfig:
        with self._lock:
            if not self.path.exists():
                return AppConfig()
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            cfg = AppConfig.model_validate(raw)
            self._check_refs(cfg)
            return cfg

    def save(self, cfg: AppConfig) -> None:
        with self._lock:
            self._check_refs(cfg)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = cfg.model_dump(mode="json", exclude_defaults=False)
            text = "# 本机配置,不入库。字段说明见 config.example.yaml。\n" + yaml.safe_dump(
                data, allow_unicode=True, sort_keys=False)
            tmp = self.path.with_suffix(".yaml.tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.path)

    @staticmethod
    def _check_refs(cfg: AppConfig) -> None:
        for kind, items in (("厂商", cfg.providers), ("模型档案", cfg.models)):
            names = [i.name for i in items]
            dup = {n for n in names if names.count(n) > 1}
            if dup:
                raise ConfigError(f"{kind}名称重复:{', '.join(sorted(dup))}")
        providers = {p.name for p in cfg.providers}
        for m in cfg.models:
            if m.provider not in providers:
                raise ConfigError(f"模型档案 {m.name} 引用的厂商 {m.provider} 不存在")
        models = {m.name for m in cfg.models}
        for field, value in cfg.roles.model_dump().items():
            if value is not None and value not in models:
                raise ConfigError(f"决策层 {field} 引用的模型档案 {value} 不存在")

    # ---- 厂商

    def upsert_provider(self, provider: ProviderConfig, *, original_name: str | None = None) -> ProviderConfig:
        """original_name 为空时新建(重名报错),否则修改该厂商。

        修改时 api_key 为空或等于掩码则沿用原来的 key;改名时同步模型档案的引用。
        """
        with self._lock:
            cfg = self.load()
            if original_name is None:  # 新建
                if cfg.provider(provider.name) is not None:
                    raise ConfigError(f"厂商 {provider.name} 已存在")
                cfg.providers.append(provider)
                self.save(cfg)
                return provider
            target = original_name
            old = cfg.provider(target)
            if old is None:
                raise ConfigError(f"厂商 {original_name} 不存在")
            if provider.api_key in ("", mask_key(old.api_key)):
                provider = provider.model_copy(update={"api_key": old.api_key})
            if provider.name != target and cfg.provider(provider.name) is not None:
                raise ConfigError(f"厂商 {provider.name} 已存在")
            cfg.providers[cfg.providers.index(old)] = provider
            for m in cfg.models:
                if m.provider == target:
                    m.provider = provider.name
            self.save(cfg)
            return provider

    def delete_provider(self, name: str) -> None:
        with self._lock:
            cfg = self.load()
            old = cfg.provider(name)
            if old is None:
                raise ConfigError(f"厂商 {name} 不存在")
            used = [m.name for m in cfg.models if m.provider == name]
            if used:
                raise ConfigError(f"厂商 {name} 仍被模型档案使用:{', '.join(used)}")
            cfg.providers.remove(old)
            self.save(cfg)

    # ---- 模型档案

    def upsert_model(self, profile: ModelProfile, *, original_name: str | None = None) -> ModelProfile:
        """original_name 为空时新建(重名报错),否则修改该档案;改名时同步各决策层的引用。"""
        with self._lock:
            cfg = self.load()
            if cfg.provider(profile.provider) is None:
                raise ConfigError(f"厂商 {profile.provider} 不存在")
            if original_name is None:  # 新建
                if cfg.model(profile.name) is not None:
                    raise ConfigError(f"模型档案 {profile.name} 已存在")
                cfg.models.append(profile)
            else:
                target = original_name
                old = cfg.model(target)
                if old is None:
                    raise ConfigError(f"模型档案 {original_name} 不存在")
                if profile.name != target and cfg.model(profile.name) is not None:
                    raise ConfigError(f"模型档案 {profile.name} 已存在")
                cfg.models[cfg.models.index(old)] = profile
                for field in Roles.model_fields:
                    if getattr(cfg.roles, field) == target:
                        setattr(cfg.roles, field, profile.name)
            self.save(cfg)
            return profile

    def delete_model(self, name: str) -> None:
        with self._lock:
            cfg = self.load()
            old = cfg.model(name)
            if old is None:
                raise ConfigError(f"模型档案 {name} 不存在")
            cfg.models.remove(old)
            for field in Roles.model_fields:
                if getattr(cfg.roles, field) == name:
                    setattr(cfg.roles, field, None)
            self.save(cfg)

    # ---- 其他设置

    def update_settings(self, *, roles: Roles | None = None, agent: AgentSettings | None = None,
                        server: ServerSettings | None = None,
                        knowledge: KnowledgeSettings | None = None, ocr: OcrSettings | None = None,
                        overlay: OverlaySettings | None = None) -> AppConfig:
        with self._lock:
            cfg = self.load()
            if roles is not None:
                cfg.roles = roles
            if agent is not None:
                cfg.agent = agent
            if ocr is not None:
                cfg.ocr = ocr
            if server is not None:
                cfg.server = server
            if knowledge is not None:
                cfg.knowledge = knowledge
            if overlay is not None:
                cfg.overlay = overlay
            self.save(cfg)
            return cfg

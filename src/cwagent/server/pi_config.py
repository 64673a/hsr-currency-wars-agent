"""本机 Pi 集成的双模型配置读写与可用模型发现(供网页端级联选择执行模型、顾问模型与思考强度)。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any

DEFAULT_THINKING = ("off", "minimal", "low", "medium", "high")
OPT_IN_THINKING = ("xhigh", "max")
VALID_THINKING = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
VALID_ROLES = ("strategic", "tactical", "chooser", "navigator")
_CACHE_TTL = 15.0
_RPC_ARGS = ["--mode", "rpc", "--no-session", "--no-mcp", "--no-skills", "--no-context-files", "--no-approve", "--offline"]
_cache_lock = threading.Lock()
_models_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def pi_agent_dir() -> Path:
    return Path(os.environ.get("PI_CODING_AGENT_DIR", str(Path.home() / ".pi" / "agent")))


def pi_config_path(agent_dir: Path | None = None) -> Path:
    custom = os.environ.get("CWAGENT_PI_CONFIG", "").strip()
    if custom:
        return Path(custom)
    return (agent_dir or pi_agent_dir()) / "extensions" / "cwagent" / "config.json"


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _find_pi_binary(agent_dir: Path) -> str | None:
    found = shutil.which("pi")
    if found:
        return found
    for name in ("pi.cmd", "pi.exe", "pi"):
        candidate = agent_dir / "bin" / name
        if candidate.is_file():
            return str(candidate)
    return None


def extract_thinking_levels(reasoning: bool, level_map: Any) -> list[str]:
    """按 Pi `getSupportedThinkingLevels` 规则计算该模型实际支持的思考档位:
    - reasoning=False 返回空列表(网页端不展示思考档位选择器);
    - off..high 默认支持,仅当 thinkingLevelMap 显式映射为 null 时隐藏;
    - xhigh / max 为 opt-in,仅当 thinkingLevelMap 显式映射到非 null 值时才支持。
    """
    if not reasoning:
        return []
    mapping = level_map if isinstance(level_map, dict) else {}
    levels: list[str] = []
    for lv in VALID_THINKING:
        if lv in mapping:
            if mapping[lv] is not None:
                levels.append(lv)
        elif lv not in OPT_IN_THINKING:
            levels.append(lv)
    return levels


def _parse_pi_list_models(output: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in output.splitlines():
        cols = re.split(r"\s{2,}", line.strip())
        if len(cols) < 6:
            continue
        provider, model_id = cols[0], cols[1]
        if provider.lower() == "provider" and model_id.lower() == "model":
            continue
        thinking = cols[-2].strip().lower() == "yes"
        vision = cols[-1].strip().lower() == "yes"
        out.append(
            {
                "id": f"{provider}/{model_id}",
                "name": model_id,
                "vision": vision,
                "reasoning": thinking,
                "thinking_levels": list(DEFAULT_THINKING) if thinking else [],
            }
        )
    out.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
    return out


def _apply_model_override(entry: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """按 Pi models.json 的 modelOverrides 规则合并覆盖字段(thinkingLevelMap 按键浅合并)。"""
    updated = dict(entry)
    if isinstance(override.get("name"), str) and override["name"].strip():
        updated["name"] = override["name"].strip()
    if isinstance(override.get("input"), list):
        updated["vision"] = "image" in override["input"]
    if "reasoning" in override and isinstance(override["reasoning"], bool):
        updated["reasoning"] = override["reasoning"]
    base_map = updated.get("_thinking_level_map")
    override_map = override.get("thinkingLevelMap")
    if isinstance(override_map, dict):
        merged_map = {**(base_map if isinstance(base_map, dict) else {}), **override_map}
        updated["_thinking_level_map"] = merged_map
    else:
        merged_map = base_map if isinstance(base_map, dict) else None
    updated["thinking_levels"] = extract_thinking_levels(bool(updated["reasoning"]), merged_map)
    return updated


def _public_model_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry["id"],
        "name": entry["name"],
        "vision": bool(entry["vision"]),
        "reasoning": bool(entry["reasoning"]),
        "thinking_levels": list(entry["thinking_levels"]),
    }


def _load_local_catalog(agent_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """合并读取 Pi 本地 models-store.json 与 models.json(自定义 models + modelOverrides)。"""
    catalog: dict[str, dict[str, Any]] = {}
    overrides: dict[str, dict[str, Any]] = {}

    store = _read_json_dict(agent_dir / "models-store.json")
    for provider, entry in store.items():
        if not isinstance(entry, dict):
            continue
        models = entry.get("models")
        if not isinstance(models, list):
            continue
        for m in models:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            model_type = m.get("type")
            if model_type is not None and model_type != "chat":
                continue
            inputs = m.get("input") if isinstance(m.get("input"), list) else []
            reasoning = bool(m.get("reasoning"))
            level_map = m.get("thinkingLevelMap") if isinstance(m.get("thinkingLevelMap"), dict) else None
            spec = f"{provider}/{m['id']}"
            catalog[spec] = {
                "id": spec,
                "name": str(m.get("name") or m["id"]),
                "vision": "image" in inputs,
                "reasoning": reasoning,
                "_thinking_level_map": dict(level_map) if level_map is not None else None,
                "thinking_levels": extract_thinking_levels(reasoning, level_map),
            }

    models_cfg = _read_json_dict(agent_dir / "models.json")
    providers = models_cfg.get("providers")
    if isinstance(providers, dict):
        for provider, pcfg in providers.items():
            if not isinstance(pcfg, dict):
                continue
            custom_models = pcfg.get("models")
            if isinstance(custom_models, list):
                for m in custom_models:
                    if not isinstance(m, dict) or not m.get("id"):
                        continue
                    model_type = m.get("type")
                    if model_type is not None and model_type != "chat":
                        continue
                    inputs = m.get("input") if isinstance(m.get("input"), list) else ["text"]
                    reasoning = bool(m.get("reasoning", False))
                    level_map = m.get("thinkingLevelMap") if isinstance(m.get("thinkingLevelMap"), dict) else None
                    spec = f"{provider}/{m['id']}"
                    catalog[spec] = {
                        "id": spec,
                        "name": str(m.get("name") or m["id"]),
                        "vision": "image" in inputs,
                        "reasoning": reasoning,
                        "_thinking_level_map": dict(level_map) if level_map is not None else None,
                        "thinking_levels": extract_thinking_levels(reasoning, level_map),
                    }
            model_overrides = pcfg.get("modelOverrides")
            if isinstance(model_overrides, dict):
                for model_id, ov in model_overrides.items():
                    if not isinstance(ov, dict) or not model_id:
                        continue
                    spec = f"{provider}/{model_id}"
                    overrides[spec] = ov
                    if spec in catalog:
                        catalog[spec] = _apply_model_override(catalog[spec], ov)

    return catalog, overrides


def _models_from_store(agent_dir: Path) -> list[dict[str, Any]]:
    catalog, _ = _load_local_catalog(agent_dir)
    out = [_public_model_entry(entry) for entry in catalog.values()]
    out.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
    return out


_refreshing: set[str] = set()


def _run_pi(pi_bin: str, resolved: Path, args: list[str], stdin: str = "") -> str:
    """跑一次 pi 命令并返回标准输出;启动失败、超时或退出码非 0 时返回空串。"""
    env = {**os.environ, "PI_CODING_AGENT_DIR": str(resolved)}
    try:
        proc = subprocess.run(
            [pi_bin, *args],
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=12,
            check=False,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def _parse_rpc_models(output: str) -> list[dict[str, Any]]:
    """解析 RPC `get_available_models` 的回答(每行一个 JSON,其他事件行跳过)。"""
    for line in output.splitlines():
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict) or msg.get("command") != "get_available_models" or not msg.get("success"):
            continue
        data = msg.get("data")
        models = data.get("models") if isinstance(data, dict) else None
        out: list[dict[str, Any]] = []
        for m in models if isinstance(models, list) else []:
            if not isinstance(m, dict) or not m.get("id") or not m.get("provider"):
                continue
            reasoning = bool(m.get("reasoning"))
            out.append(
                {
                    "id": f"{m['provider']}/{m['id']}",
                    "name": str(m.get("name") or m["id"]),
                    "vision": "image" in (m.get("input") or []),
                    "reasoning": reasoning,
                    "thinking_levels": extract_thinking_levels(reasoning, m.get("thinkingLevelMap")),
                }
            )
        out.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
        return out
    return []


def _fetch_cli_models(
    resolved: Path,
    store_map: dict[str, dict[str, Any]],
    overrides_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    pi_bin = _find_pi_binary(resolved)
    if not pi_bin:
        return []
    # RPC 给的是 Pi 合并好的完整模型信息(内置模型的 thinkingLevelMap 也在);不连 MCP、不留会话
    models = _parse_rpc_models(_run_pi(pi_bin, resolved, _RPC_ARGS, '{"type":"get_available_models"}\n'))
    if models:
        return models
    # RPC 用不了时退回表格输出:里面没有思考档位,用本地目录补,补不到的按默认档位
    models = _parse_pi_list_models(_run_pi(pi_bin, resolved, ["--list-models"]))
    overrides = overrides_map or {}
    for idx, m in enumerate(models):
        meta = store_map.get(m["id"])
        if meta:
            m["name"] = meta["name"]
            m["vision"] = bool(meta["vision"])
            m["reasoning"] = bool(meta["reasoning"])
            m["thinking_levels"] = list(meta["thinking_levels"])
        elif m["id"] in overrides:
            models[idx] = _public_model_entry(_apply_model_override(m, overrides[m["id"]]))
    models.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
    return models


def _refresh_cli_async(
    resolved: Path,
    store_map: dict[str, dict[str, Any]],
    overrides_map: dict[str, dict[str, Any]],
) -> None:
    key = str(resolved)
    with _cache_lock:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def _run() -> None:
        try:
            models = _fetch_cli_models(resolved, store_map, overrides_map)
            if models:
                with _cache_lock:
                    _models_cache[key] = (
                        time.monotonic(),
                        [dict(m, thinking_levels=list(m["thinking_levels"])) for m in models],
                    )
        finally:
            with _cache_lock:
                _refreshing.discard(key)

    threading.Thread(target=_run, daemon=True).start()


def list_pi_models(agent_dir: Path | None = None, *, use_cache: bool = True) -> list[dict[str, Any]]:
    """读取本机 Pi 的可用模型列表:有本地 models-store.json 时毫秒级返回并在后台向 Pi 核对,没有时直接问 Pi。"""
    resolved = (agent_dir or pi_agent_dir()).expanduser().resolve()
    key = str(resolved)
    now = time.monotonic()
    if use_cache:
        with _cache_lock:
            cached = _models_cache.get(key)
            if cached and now - cached[0] < _CACHE_TTL:
                return [dict(m, thinking_levels=list(m["thinking_levels"])) for m in cached[1]]

    catalog, overrides_map = _load_local_catalog(resolved)
    store_models = [_public_model_entry(entry) for entry in catalog.values()]
    store_models.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
    store_map = {m["id"]: m for m in store_models}

    # models-store.json 为空时(没在交互模式里联网刷新过)本地只有 models.json 的自定义模型,缺内置模型,要等 Pi 回答
    if store_models and _read_json_dict(resolved / "models-store.json"):
        with _cache_lock:
            _models_cache[key] = (now, [dict(m, thinking_levels=list(m["thinking_levels"])) for m in store_models])
        _refresh_cli_async(resolved, store_map, overrides_map)
        return store_models

    models = _fetch_cli_models(resolved, store_map, overrides_map) or store_models
    with _cache_lock:
        _models_cache[key] = (now, [dict(m, thinking_levels=list(m["thinking_levels"])) for m in models])
    return models


def _validate_model(spec: str, field: str) -> str:
    cleaned = spec.strip()
    if not cleaned:
        return ""
    if "/" not in cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ValueError(f"{field} 必须是 provider/modelId 格式")
    return cleaned


def _validate_thinking(level: str, *, allow_empty: bool) -> str:
    cleaned = level.strip().lower()
    if allow_empty and not cleaned:
        return ""
    if cleaned not in VALID_THINKING:
        raise ValueError(f"无效思考强度:{level}")
    return cleaned


def summary_model_label(executor: str, advisor: str, *, advisor_active: bool = True) -> str:
    """合成写入 external_agents.json 与对局记录的模型展示串。"""
    ex = executor.strip()
    ad = advisor.strip() if advisor_active else ""
    # 没选执行模型时跟随 Pi 当前模型,不能只写顾问,否则记录里像是顾问在下
    return f"{ex or 'Pi 当前模型'} + {ad}" if ad else ex


def summary_effort_label(
    executor_thinking: str,
    advisor_model: str,
    advisor_thinking: str,
    *,
    advisor_active: bool = True,
) -> str:
    ex = executor_thinking.strip()
    ad = advisor_thinking.strip() if (advisor_active and advisor_model.strip()) else ""
    if ad and ex != ad:
        return f"{ex or '默认'} / {ad}"
    return ex


def summary_labels(cfg: dict[str, Any]) -> tuple[str, str]:
    """read_pi_config 的结果 → 对局记录里的(模型, 思考强度)。"""
    active = bool(cfg["advisor_model"] and (cfg["advisor_roles"] or cfg["advisor_on_demand"]))
    return (
        summary_model_label(cfg["executor_model"], cfg["advisor_model"], advisor_active=active),
        summary_effort_label(
            cfg["executor_thinking"], cfg["advisor_model"], cfg["advisor_thinking"], advisor_active=active
        ),
    )


def read_pi_config(agent_dir: Path | None = None, config_path: Path | None = None) -> dict[str, Any]:
    resolved_dir = (agent_dir or pi_agent_dir()).expanduser().resolve()
    cfg_path = (config_path or pi_config_path(resolved_dir)).expanduser().resolve()
    models = list_pi_models(resolved_dir)
    return {"available": cfg_path.is_file() or bool(models), "models": models, **read_pi_settings(cfg_path)}


def read_pi_settings(cfg_path: Path | None = None) -> dict[str, Any]:
    """只读扩展的 config.json(不查模型列表);安装脚本、Pi 里的 /cwagent 和网页写的都是它。"""
    raw = _read_json_dict((cfg_path or pi_config_path(pi_agent_dir())).expanduser().resolve())

    exec_thinking = str(raw.get("executorThinking") or "").strip().lower()
    if exec_thinking not in VALID_THINKING:
        exec_thinking = ""

    adv_thinking = str(raw.get("advisorThinking") or "high").strip().lower()
    if adv_thinking not in VALID_THINKING:
        adv_thinking = "high"

    raw_roles = raw.get("advisorRoles")
    if isinstance(raw_roles, list):
        roles = [str(r).strip().lower() for r in raw_roles if str(r).strip().lower() in VALID_ROLES]
    else:
        roles = ["strategic"]

    return {
        "executor_model": str(raw.get("executorModel") or "").strip(),
        "executor_thinking": exec_thinking,
        "advisor_model": str(raw.get("advisorModel") or "").strip(),
        "advisor_thinking": adv_thinking,
        "advisor_roles": roles,
        "advisor_on_demand": bool(raw.get("advisorOnDemand", True)),
        "auto_continue": bool(raw.get("autoContinue", True)),
    }


def write_pi_config(
    *,
    executor_model: str | None = None,
    executor_thinking: str | None = None,
    advisor_model: str | None = None,
    advisor_thinking: str | None = None,
    advisor_roles: list[str] | None = None,
    advisor_on_demand: bool | None = None,
    auto_continue: bool | None = None,
    agent_dir: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    resolved_dir = (agent_dir or pi_agent_dir()).expanduser().resolve()
    cfg_path = (config_path or pi_config_path(resolved_dir)).expanduser().resolve()
    data = _read_json_dict(cfg_path)
    data.setdefault("mcpUrl", "http://127.0.0.1:8770/mcp?agent=pi")

    if executor_model is not None:
        data["executorModel"] = _validate_model(executor_model, "执行模型")
    if executor_thinking is not None:
        data["executorThinking"] = _validate_thinking(executor_thinking, allow_empty=True)
    if advisor_model is not None:
        data["advisorModel"] = _validate_model(advisor_model, "顾问模型")
    if advisor_thinking is not None:
        data["advisorThinking"] = _validate_thinking(advisor_thinking, allow_empty=False)
    if advisor_roles is not None:
        cleaned_roles: list[str] = []
        for r in advisor_roles:
            role = str(r).strip().lower()
            if not role:
                continue
            if role not in VALID_ROLES:
                raise ValueError(f"无效决策层:{r}")
            if role not in cleaned_roles:
                cleaned_roles.append(role)
        data["advisorRoles"] = cleaned_roles
    if advisor_on_demand is not None:
        data["advisorOnDemand"] = bool(advisor_on_demand)
    if auto_continue is not None:
        data["autoContinue"] = bool(auto_continue)

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, cfg_path)
    return read_pi_config(resolved_dir, cfg_path)

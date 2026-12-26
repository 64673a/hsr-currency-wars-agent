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

VALID_THINKING = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
VALID_ROLES = ("strategic", "tactical", "chooser", "navigator")
_CACHE_TTL = 15.0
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
        data = json.loads(path.read_text(encoding="utf-8"))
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
    """根据 Pi models-store 的 reasoning 与 thinkingLevelMap 计算该模型实际支持的思考档位。"""
    if not reasoning:
        return []
    if isinstance(level_map, dict):
        levels: list[str] = []
        if "off" in level_map:
            levels.append("off")
        for lv in VALID_THINKING:
            if lv == "off":
                continue
            if level_map.get(lv) is not None:
                levels.append(lv)
        return levels if len(levels) > 1 or (len(levels) == 1 and levels[0] != "off") else ["off"]
    return list(VALID_THINKING)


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
                "thinking_levels": list(VALID_THINKING) if thinking else [],
            }
        )
    out.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
    return out


def _models_from_store(agent_dir: Path) -> list[dict[str, Any]]:
    store = _read_json_dict(agent_dir / "models-store.json")
    out: list[dict[str, Any]] = []
    for provider, entry in store.items():
        if not isinstance(entry, dict):
            continue
        models = entry.get("models")
        if not isinstance(models, list):
            continue
        for m in models:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            inputs = m.get("input") if isinstance(m.get("input"), list) else []
            reasoning = bool(m.get("reasoning"))
            levels = extract_thinking_levels(reasoning, m.get("thinkingLevelMap"))
            out.append(
                {
                    "id": f"{provider}/{m['id']}",
                    "name": str(m.get("name") or m["id"]),
                    "vision": "image" in inputs,
                    "reasoning": reasoning,
                    "thinking_levels": levels,
                }
            )
    out.sort(key=lambda item: (0 if item["vision"] else 1, item["id"]))
    return out


_refreshing: set[str] = set()


def _fetch_cli_models(resolved: Path, store_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    pi_bin = _find_pi_binary(resolved)
    if not pi_bin:
        return []
    env = os.environ.copy()
    env["PI_CODING_AGENT_DIR"] = str(resolved)
    try:
        proc = subprocess.run(
            [pi_bin, "--list-models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=12,
            check=False,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if proc.returncode != 0:
            return []
        models = _parse_pi_list_models(proc.stdout)
        for m in models:
            meta = store_map.get(m["id"])
            if meta:
                m["name"] = meta["name"]
                m["reasoning"] = meta["reasoning"]
                m["thinking_levels"] = list(meta["thinking_levels"])
        return models
    except (OSError, subprocess.SubprocessError):
        return []


def _refresh_cli_async(resolved: Path, store_map: dict[str, dict[str, Any]]) -> None:
    key = str(resolved)
    with _cache_lock:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def _run() -> None:
        try:
            models = _fetch_cli_models(resolved, store_map)
            if models:
                with _cache_lock:
                    _models_cache[key] = (time.monotonic(), [dict(m, thinking_levels=list(m["thinking_levels"])) for m in models])
        finally:
            with _cache_lock:
                _refreshing.discard(key)

    threading.Thread(target=_run, daemon=True).start()


def list_pi_models(agent_dir: Path | None = None, *, use_cache: bool = True) -> list[dict[str, Any]]:
    """读取本机 Pi 的可用模型列表:有本地 models-store.json 时毫秒级返回并在后台刷新 `pi --list-models`。"""
    resolved = (agent_dir or pi_agent_dir()).expanduser().resolve()
    key = str(resolved)
    now = time.monotonic()
    if use_cache:
        with _cache_lock:
            cached = _models_cache.get(key)
            if cached and now - cached[0] < _CACHE_TTL:
                return [dict(m, thinking_levels=list(m["thinking_levels"])) for m in cached[1]]

    store_models = _models_from_store(resolved)
    store_map = {m["id"]: m for m in store_models}

    if store_models:
        with _cache_lock:
            _models_cache[key] = (now, [dict(m, thinking_levels=list(m["thinking_levels"])) for m in store_models])
        _refresh_cli_async(resolved, store_map)
        return store_models

    models = _fetch_cli_models(resolved, store_map)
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
    if ex and ad:
        return f"{ex} + {ad}"
    return ex or ad


def summary_effort_label(
    executor_thinking: str,
    advisor_model: str,
    advisor_thinking: str,
    *,
    advisor_active: bool = True,
) -> str:
    ex = executor_thinking.strip()
    ad = advisor_thinking.strip() if (advisor_active and advisor_model.strip()) else ""
    if ex and ad and ex != ad:
        return f"{ex} / {ad}"
    return ex or ad


def read_pi_config(agent_dir: Path | None = None, config_path: Path | None = None) -> dict[str, Any]:
    resolved_dir = (agent_dir or pi_agent_dir()).expanduser().resolve()
    cfg_path = (config_path or pi_config_path(resolved_dir)).expanduser().resolve()
    raw = _read_json_dict(cfg_path)
    models = list_pi_models(resolved_dir)
    available = cfg_path.is_file() or bool(models)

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
        "available": available,
        "models": models,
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
    data.setdefault("mcpUrl", "http://127.0.0.1:8770/mcp")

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

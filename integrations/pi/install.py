"""将 cwagent 安装为 Pi 集成(原生 MCP 配置 + cwagent-play skill + 双模型顾问与续行扩展)。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

DEFAULT_URL = "http://127.0.0.1:8770/mcp"
DEFAULT_WAIT = 1800
AGENT = "pi"
VALID_THINKING = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
VALID_ROLES = ("strategic", "tactical", "chooser", "navigator")


def normalize_url(raw: str, wait: int | None = DEFAULT_WAIT) -> str:
    """校验并规范化 cwagent MCP 地址;自动补全 /mcp、wait 与 agent=pi。"""
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("--url 必须是 http:// 或 https:// 开头的 cwagent 地址")
    path = parts.path or ""
    if path in ("", "/"):
        path = "/mcp"
    elif not path.endswith("/mcp"):
        raise ValueError("--url 路径必须是根目录或以 /mcp 结尾")

    query_items = list(parse_qsl(parts.query, keep_blank_values=False))
    if wait is not None:
        if not 1 <= wait <= 3600:
            raise ValueError("--wait 必须在 1 到 3600 秒之间")
        query_items = [(k, v) for k, v in query_items if k != "wait"]
        query_items.append(("wait", str(wait)))
    elif not any(k == "wait" for k, _ in query_items):
        query_items.append(("wait", str(DEFAULT_WAIT)))
    if not any(k == "agent" for k, _ in query_items):
        query_items.append(("agent", AGENT))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query_items), ""))


def strip_wait(url: str) -> str:
    """去掉 wait 参数,保留 agent 等其余参数(供扩展直调 rules/snapshot/hook 时保持 agent=pi)。"""
    parts = urlsplit(url)
    query_items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False) if k != "wait"]
    if not any(k == "agent" for k, _ in query_items):
        query_items.append(("agent", AGENT))
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/mcp", urlencode(query_items), ""))


def strip_query(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/mcp", "", ""))


def parse_roles(raw: str) -> list[str]:
    if not raw.strip() or raw.strip().lower() in ("none", "off"):
        return []
    roles: list[str] = []
    for item in raw.split(","):
        role = item.strip().lower()
        if not role:
            continue
        if role not in VALID_ROLES:
            raise ValueError(f"无效决策层 {role!r},可选: {', '.join(VALID_ROLES)}")
        if role not in roles:
            roles.append(role)
    return roles


def validate_model_spec(spec: str, flag: str) -> str:
    cleaned = spec.strip()
    if not cleaned:
        return ""
    if "/" not in cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ValueError(f"{flag} 必须是 provider/modelId 格式,例如 kimi-coding/k3.2-flash")
    return cleaned


def default_agent_dir() -> Path:
    return Path(os.environ.get("PI_CODING_AGENT_DIR", str(Path.home() / ".pi" / "agent")))


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _read_json_dict_strict(path: Path) -> dict[str, Any]:
    """严格读取 JSON 对象(兼容 UTF-8 BOM);文件损坏或结构不合法时抛 ValueError,避免静默覆盖已有配置。"""
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ValueError(f"无法读取 {path}: {e}") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"{path} 不是合法的 JSON({e}),为避免覆盖现有配置已中止安装;请先修正该文件后重试") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} 顶层必须是 JSON 对象,为避免覆盖现有配置已中止安装")
    return data


def _find_pi_binary(agent_dir: Path) -> str | None:
    found = shutil.which("pi")
    if found:
        return found
    for name in ("pi.cmd", "pi.exe", "pi"):
        candidate = agent_dir / "bin" / name
        if candidate.is_file():
            return str(candidate)
    return None


def parse_pi_list_models(output: str) -> list[tuple[str, str, bool]]:
    """解析 `pi --list-models` 表格输出:[(provider/id, model_id, supports_image)]。"""
    out: list[tuple[str, str, bool]] = []
    for line in output.splitlines():
        cols = re.split(r"\s{2,}", line.strip())
        if len(cols) < 6:
            continue
        provider, model_id = cols[0], cols[1]
        if provider.lower() == "provider" and model_id.lower() == "model":
            continue
        has_img = cols[-1].strip().lower() == "yes"
        out.append((f"{provider}/{model_id}", model_id, has_img))
    out.sort(key=lambda item: (0 if item[2] else 1, item[0]))
    return out


def list_pi_models(agent_dir: Path) -> list[tuple[str, str, bool]]:
    """优先调用 `pi --list-models` 获取实时可用模型列表,失败时回退读取 models-store.json。"""
    pi_bin = _find_pi_binary(agent_dir)
    if pi_bin:
        env = os.environ.copy()
        env["PI_CODING_AGENT_DIR"] = str(agent_dir)
        try:
            proc = subprocess.run(
                [pi_bin, "--list-models"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                parsed = parse_pi_list_models(proc.stdout)
                if parsed:
                    return parsed
        except (OSError, subprocess.SubprocessError):
            pass
    return list_stored_models(agent_dir)


def list_stored_models(agent_dir: Path) -> list[tuple[str, str, bool]]:
    """从 Pi 的 models-store.json 读取已缓存模型列表:[(provider/id, name, supports_image)]。"""
    store = _read_json_dict(agent_dir / "models-store.json")
    out: list[tuple[str, str, bool]] = []
    for provider, entry in store.items():
        if not isinstance(entry, dict):
            continue
        models = entry.get("models")
        if not isinstance(models, list):
            continue
        for m in models:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            spec = f"{provider}/{m['id']}"
            name = str(m.get("name") or m["id"])
            inputs = m.get("input") if isinstance(m.get("input"), list) else []
            has_img = "image" in inputs
            out.append((spec, name, has_img))
    out.sort(key=lambda item: (0 if item[2] else 1, item[0]))
    return out


def _prompt_model(title: str, models: list[tuple[str, str, bool]], current: str, *, allow_empty: bool) -> str:
    print(f"\n{title}")
    if allow_empty:
        print("  0. 不设置 / 关闭")
    for idx, (spec, name, has_img) in enumerate(models, 1):
        img_tag = " [图]" if has_img else ""
        mark = " (当前)" if spec == current else ""
        print(f"  {idx}. {spec} ({name}{img_tag}){mark}")
    hint = f"输入编号或 provider/modelId(直接回车保持 {current or '空'}): "
    while True:
        ans = input(hint).strip()
        if not ans:
            return current
        if allow_empty and ans == "0":
            return ""
        if ans.isdigit():
            i = int(ans)
            if 1 <= i <= len(models):
                return models[i - 1][0]
        if "/" in ans and not ans.startswith("/") and not ans.endswith("/"):
            return ans
        print("输入无效,请填编号或 provider/modelId。")


def merge_mcp_json(agent_dir: Path, mcp_url: str, timeout: int) -> Path:
    """在 ~/.pi/agent/mcp.json 中合并 cwagent MCP 配置(保留其余服务器;解析失败时不覆写)。"""
    mcp_path = agent_dir / "mcp.json"
    cfg = _read_json_dict_strict(mcp_path)
    servers = cfg.get("mcpServers")
    if servers is None:
        servers = {}
        cfg["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise ValueError(f"{mcp_path} 的 mcpServers 字段必须是 JSON 对象,为避免覆盖现有配置已中止安装")
    servers["cwagent"] = {
        "url": mcp_url,
        "timeout": timeout,
        "exposure": "direct",
        "toolExposure": {"hook": "hidden"},
        "description": "《崩坏:星穹铁道》货币战争 AI agent 控制服务",
    }
    mcp_path.parent.mkdir(parents=True, exist_ok=True)
    target = mcp_path.resolve()   # 是软链接时改它指向的文件,不把链接换掉
    tmp = target.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    tmp.touch(mode=0o600)         # 里面可能有别的服务器的令牌
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if target.exists():
        shutil.copymode(target, tmp)
    os.replace(tmp, target)
    return mcp_path


def install(
    *,
    mcp_url: str,
    timeout: int,
    agent_dir: Path,
    executor_model: str | None = None,
    executor_thinking: str | None = None,
    advisor_model: str | None = None,
    advisor_thinking: str | None = None,
    advisor_roles: list[str] | None = None,
    with_extension: bool = True,
    source_dir: Path | None = None,
) -> dict[str, Path]:
    src = source_dir or Path(__file__).resolve().parent
    agent_dir.mkdir(parents=True, exist_ok=True)

    mcp_path = merge_mcp_json(agent_dir, mcp_url, timeout)

    skill_dst = agent_dir / "skills" / "cwagent-play" / "SKILL.md"
    skill_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src / "skills" / "cwagent-play" / "SKILL.md", skill_dst)

    result: dict[str, Path] = {"mcp": mcp_path, "skill": skill_dst}
    ext_dir = agent_dir / "extensions" / "cwagent"
    if with_extension:
        ext_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("core.ts", "index.ts"):
            shutil.copy2(src / "extensions" / "cwagent" / fname, ext_dir / fname)

        cfg_path = ext_dir / "config.json"
        existing = _read_json_dict(cfg_path)
        ext_cfg = {
            **existing,   # advisorTimeoutMs 等没有安装参数的设置原样保留
            "mcpUrl": strip_wait(mcp_url),
            "executorModel": existing.get("executorModel", "") if executor_model is None else executor_model,
            "executorThinking": existing.get("executorThinking", "") if executor_thinking is None else executor_thinking,
            "advisorModel": existing.get("advisorModel", "") if advisor_model is None else advisor_model,
            "advisorThinking": existing.get("advisorThinking", "high") if advisor_thinking is None else advisor_thinking,
            "advisorRoles": list(advisor_roles) if advisor_roles is not None else existing.get("advisorRoles", ["strategic"]),
            "advisorOnDemand": existing.get("advisorOnDemand", True),
            "autoContinue": existing.get("autoContinue", True),
        }
        cfg_path.write_text(json.dumps(ext_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result["extension"] = ext_dir
        result["config"] = cfg_path
    elif ext_dir.exists():
        shutil.rmtree(ext_dir)
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL, help=f"cwagent serve 或 /mcp 地址(默认 {DEFAULT_URL})")
    parser.add_argument("--wait", type=int, default=None, help=f"MCP 长等待秒数(1-3600;默认 {DEFAULT_WAIT})")
    parser.add_argument("--timeout", type=int, default=None, help="Pi MCP 单次请求超时秒数(默认 wait+120,不低于 1920)")
    parser.add_argument("--agent-dir", type=Path, help="Pi 配置目录(默认 $PI_CODING_AGENT_DIR 或 ~/.pi/agent)")
    parser.add_argument("--executor", default=None, help="执行模型(provider/modelId,如 kimi-coding/k3.2-flash)")
    parser.add_argument("--executor-thinking", default=None, choices=("", *VALID_THINKING), help="执行思考强度(留空跟随 Pi 默认)")
    parser.add_argument("--advisor", default=None, help="顾问模型(provider/modelId,如 kimi-coding/k3.1-pro;空串关闭)")
    parser.add_argument("--advisor-thinking", default=None, choices=VALID_THINKING, help="顾问思考强度(首次安装默认 high,重装省略时保留原值)")
    parser.add_argument("--advisor-roles", default=None, help="自动触发顾问的决策层,逗号分隔(默认 strategic;可选 strategic,chooser,tactical,navigator 或 none)")
    parser.add_argument("--interactive", action="store_true", help="交互式从 Pi 本地模型目录中选择执行模型和顾问模型")
    parser.add_argument("--no-extension", action="store_true", help="不安装双模型顾问与自动续行扩展,只安装 MCP 和 skill")
    args = parser.parse_args(argv)

    try:
        mcp_url = normalize_url(args.url, wait=args.wait)
        wait_val = dict(parse_qsl(urlsplit(mcp_url).query)).get("wait", str(DEFAULT_WAIT))
        timeout = args.timeout if args.timeout is not None else max(int(wait_val) + 120, 1920)
        if timeout <= 0:
            raise ValueError("--timeout 必须大于 0")
        executor = validate_model_spec(args.executor, "--executor") if args.executor is not None else None
        advisor = validate_model_spec(args.advisor, "--advisor") if args.advisor is not None else None
        roles = parse_roles(args.advisor_roles) if args.advisor_roles is not None else None
    except ValueError as e:
        parser.error(str(e))

    agent_dir = (args.agent_dir or default_agent_dir()).expanduser().resolve()
    if args.interactive and not args.no_extension:
        models = list_pi_models(agent_dir)
        existing = _read_json_dict(agent_dir / "extensions" / "cwagent" / "config.json")
        if models:
            if executor is None:
                executor = _prompt_model("选择执行模型 (Executor):", models, str(existing.get("executorModel") or ""), allow_empty=True)
            if advisor is None:
                advisor = _prompt_model("选择顾问模型 (Advisor):", models, str(existing.get("advisorModel") or ""), allow_empty=True)
        else:
            print("未从 Pi 获取到模型列表,跳过交互选择(进入 Pi 后可用 /cwagent 选择)。")

    try:
        installed = install(
            mcp_url=mcp_url,
            timeout=timeout,
            agent_dir=agent_dir,
            executor_model=executor,
            executor_thinking=args.executor_thinking,
            advisor_model=advisor,
            advisor_thinking=args.advisor_thinking,
            advisor_roles=roles,
            with_extension=not args.no_extension,
        )
    except ValueError as e:
        parser.error(str(e))

    lines = [
        f"已写入 Pi MCP 配置: {installed['mcp']}",
        f"  MCP 地址: {mcp_url} (timeout={timeout}s, exposure=direct)",
        f"已安装 Skill: {installed['skill']}",
    ]
    if "extension" in installed:
        cfg = _read_json_dict(installed["config"])
        lines += [
            f"已安装双模型顾问与续行扩展: {installed['extension']}",
            f"  执行模型: {cfg.get('executorModel') or '(跟随 Pi 当前模型)'}",
            f"  顾问模型: {cfg.get('advisorModel') or '(未启用,进 Pi 后用 /cwagent 选择)'}",
            f"  顾问触发层: {', '.join(cfg.get('advisorRoles') or []) or '仅主动询问'} (思考强度: {cfg.get('advisorThinking')})",
        ]
    else:
        lines.append("扩展: 未安装(--no-extension)")
    lines.append("运行 `pi mcp list` 可检查连通性;在单独空目录启动 `pi`,用 `/cwagent` 选模型或 `/cwagent-play A8-1` 开局。")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

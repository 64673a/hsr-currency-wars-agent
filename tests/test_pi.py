"""Pi 集成测试:install.py、TypeScript 核心逻辑与真实 /mcp 端点交互。"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from cwagent.config import ConfigStore
from cwagent.llm.external import BRIDGE
from cwagent.memory import MemoryStore
from cwagent.orchestrator import screens
from cwagent.server import create_app

INTEGRATION_DIR = Path(__file__).resolve().parent.parent / "integrations" / "pi"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


install_mod = _load_module("cwagent_pi_install", INTEGRATION_DIR / "install.py")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def mcp_server(tmp_path):
    BRIDGE.system = ""
    app = create_app(
        config_store=ConfigStore(tmp_path / "c.yaml"),
        knowledge_path=tmp_path / "none.sqlite",
        templates_dir=tmp_path / "tpl",
        web_dist=tmp_path / "dist",
        runs_dir=tmp_path / "runs",
        memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"),
        device_factory=None,
        agents_file=tmp_path / "agents.json",
    )
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    srv.should_exit = True
    thread.join(5)


def test_static_files():
    skill = (INTEGRATION_DIR / "skills" / "cwagent-play" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: cwagent-play\ndescription:")
    assert "cwagent_ask_advisor" in skill
    assert "(规则全文到此结束)" in skill

    assert (INTEGRATION_DIR / "extensions" / "cwagent" / "core.ts").is_file()
    assert (INTEGRATION_DIR / "extensions" / "cwagent" / "index.ts").is_file()
    assert (INTEGRATION_DIR / "README.md").is_file()


def test_normalize_url_and_parsers():
    assert install_mod.normalize_url("http://192.168.0.200:8770") == "http://192.168.0.200:8770/mcp?wait=1800&agent=pi"
    assert install_mod.normalize_url("http://127.0.0.1:8770/", wait=600) == "http://127.0.0.1:8770/mcp?wait=600&agent=pi"
    assert install_mod.normalize_url("http://127.0.0.1:8770/mcp?wait=300", wait=None) == "http://127.0.0.1:8770/mcp?wait=300&agent=pi"
    assert install_mod.normalize_url("http://127.0.0.1:8770/mcp?agent=custom") == "http://127.0.0.1:8770/mcp?agent=custom&wait=1800"

    with pytest.raises(ValueError):
        install_mod.normalize_url("ftp://127.0.0.1:8770/mcp")
    with pytest.raises(ValueError):
        install_mod.normalize_url("http://127.0.0.1:8770/other")
    with pytest.raises(ValueError):
        install_mod.normalize_url("http://127.0.0.1:8770", wait=0)

    assert install_mod.parse_roles("strategic,chooser") == ["strategic", "chooser"]
    assert install_mod.parse_roles("none") == []
    with pytest.raises(ValueError):
        install_mod.parse_roles("strategic,unknown")

    assert install_mod.validate_model_spec("kimi-coding/k3.2-flash", "--executor") == "kimi-coding/k3.2-flash"
    assert install_mod.validate_model_spec("", "--advisor") == ""
    with pytest.raises(ValueError):
        install_mod.validate_model_spec("k3.2-flash", "--executor")


def test_install_merges_mcp_and_preserves_models(tmp_path):
    agent_dir = tmp_path / ".pi" / "agent"
    agent_dir.mkdir(parents=True)
    # 预先放入另一个 MCP 服务,安装 cwagent 不应覆盖它
    (agent_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"other": {"command": "echo", "args": ["hi"]}}}),
        encoding="utf-8",
    )

    install_mod.main(
        [
            "--url",
            "http://192.168.0.200:8770",
            "--agent-dir",
            str(agent_dir),
            "--executor",
            "kimi-coding/k3.2-flash",
            "--advisor",
            "kimi-coding/k3.1-pro",
            "--advisor-thinking",
            "xhigh",
            "--advisor-roles",
            "strategic,chooser",
        ]
    )

    mcp_cfg = json.loads((agent_dir / "mcp.json").read_text(encoding="utf-8"))
    assert "other" in mcp_cfg["mcpServers"]
    cw = mcp_cfg["mcpServers"]["cwagent"]
    assert cw["url"] == "http://192.168.0.200:8770/mcp?wait=1800&agent=pi"
    assert cw["timeout"] == 1920
    assert cw["exposure"] == "direct"
    assert cw["toolExposure"] == {"hook": "hidden"}

    assert (agent_dir / "skills" / "cwagent-play" / "SKILL.md").is_file()
    assert (agent_dir / "extensions" / "cwagent" / "index.ts").is_file()
    assert (agent_dir / "extensions" / "cwagent" / "core.ts").is_file()

    ext_cfg = json.loads((agent_dir / "extensions" / "cwagent" / "config.json").read_text(encoding="utf-8"))
    assert ext_cfg == {
        "mcpUrl": "http://192.168.0.200:8770/mcp?agent=pi",
        "executorModel": "kimi-coding/k3.2-flash",
        "executorThinking": "",
        "advisorModel": "kimi-coding/k3.1-pro",
        "advisorThinking": "xhigh",
        "advisorRoles": ["strategic", "chooser"],
        "advisorOnDemand": True,
        "autoContinue": True,
    }

    # 重装不传 --executor / --advisor / --advisor-thinking 应保留原配置(包括 advisorThinking)
    install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir)])
    ext_cfg2 = json.loads((agent_dir / "extensions" / "cwagent" / "config.json").read_text(encoding="utf-8"))
    assert ext_cfg2["mcpUrl"] == "http://127.0.0.1:8770/mcp?agent=pi"
    assert ext_cfg2["executorModel"] == "kimi-coding/k3.2-flash"
    assert ext_cfg2["advisorModel"] == "kimi-coding/k3.1-pro"
    assert ext_cfg2["advisorThinking"] == "xhigh"
    assert ext_cfg2["advisorRoles"] == ["strategic", "chooser"]

    # --no-extension 应移除扩展目录
    install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir), "--no-extension"])
    assert not (agent_dir / "extensions" / "cwagent").exists()


def test_install_mcp_json_bom_and_invalid_json_protection(tmp_path):
    """验证 install.py 容忍 UTF-8 BOM,且 mcp.json 损坏或结构异常时报错退出而不覆写原有配置。"""
    agent_dir = tmp_path / ".pi" / "agent"
    agent_dir.mkdir(parents=True)
    mcp_path = agent_dir / "mcp.json"

    # 1. 带 UTF-8 BOM 的合法 mcp.json 应正常合并并保留其余服务器
    bom_payload = json.dumps({"mcpServers": {"keepme": {"command": "echo", "args": ["ok"]}}})
    mcp_path.write_bytes(b"\xef\xbb\xbf" + bom_payload.encode("utf-8"))
    install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir)])
    merged = json.loads(mcp_path.read_text(encoding="utf-8"))
    assert "keepme" in merged["mcpServers"]
    assert "cwagent" in merged["mcpServers"]

    # 2. 含语法错误(例如尾逗号)的 mcp.json 必须拒绝安装且不修改原文件
    broken = '{\n  "mcpServers": {\n    "keepme": {"command": "echo",},\n  }\n}\n'
    mcp_path.write_text(broken, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir)])
    assert exc.value.code != 0
    assert mcp_path.read_text(encoding="utf-8") == broken

    # 3. 顶层不是对象或 mcpServers 不是对象时同样拒绝安装且不修改原文件
    for bad_content in ("[]", '{"mcpServers": "oops"}'):
        mcp_path.write_text(bad_content, encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir)])
        assert exc.value.code != 0
        assert mcp_path.read_text(encoding="utf-8") == bad_content


def test_list_stored_models_prioritizes_vision(tmp_path):
    agent_dir = tmp_path / ".pi" / "agent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "models-store.json").write_text(
        json.dumps(
            {
                "minimax-cn": {
                    "models": [
                        {"id": "MiniMax-M2.7", "name": "M2.7", "input": ["text"]},
                        {"id": "DeepSeek-Flash", "name": "DS Flash", "input": ["text", "image"]},
                    ]
                },
                "kimi-coding": {
                    "models": [
                        {"id": "k3.2-flash", "name": "K3.2 Flash", "input": ["text", "image"]},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    models = install_mod.list_stored_models(agent_dir)
    assert [m[0] for m in models] == [
        "kimi-coding/k3.2-flash",
        "minimax-cn/DeepSeek-Flash",
        "minimax-cn/MiniMax-M2.7",
    ]
    assert [m[2] for m in models] == [True, True, False]

    parsed = install_mod.parse_pi_list_models(
        "provider     model               context  max-out  thinking  images\n"
        "minimax-cn   MiniMax-M2.7        204.8K   131.1K   yes       no    \n"
        "minimax-cn   MiniMax-M4          1M       262.1K   yes       yes   \n"
        "kimi-coding  k3.2-flash          1.0M     1.0M     yes       yes   \n"
    )
    assert [m[0] for m in parsed] == [
        "kimi-coding/k3.2-flash",
        "minimax-cn/MiniMax-M4",
        "minimax-cn/MiniMax-M2.7",
    ]
    assert [m[2] for m in parsed] == [True, True, False]


def _run_node_ts(script: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("需要 Node.js 22+ 来直接验证 core.ts")
    proc = subprocess.run(
        [node, "--experimental-strip-types", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_core_ts_matches_python_screens_and_trigger_logic():
    core_uri = (INTEGRATION_DIR / "extensions" / "cwagent" / "core.ts").as_uri()
    script = f"""
import * as core from {json.dumps(core_uri)};

const cfg = {{
  ...core.DEFAULT_CONFIG,
  executorModel: "kimi-coding/k3.2-flash",
  advisorModel: "kimi-coding/k3.1-pro",
  advisorRoles: ["strategic"],
}};

const openingStrategic = core.parseTurnMeta("【第 3 轮 · 新回合 · 对局 run_1】\\n## 当前界面\\n程序判断的界面类型:strategy_choice\\n请选择投资策略");
const sameTurnRetry = core.parseTurnMeta("【第 3 轮 · 对局 run_1】\\n## 现在的界面\\n程序判断的界面类型:strategy_choice");
const nextTurnSameScreen = core.parseTurnMeta("【第 4 轮 · 对局 run_1】\\n## 现在的界面\\n程序判断的界面类型:strategy_choice");
const popupStrategic = core.parseTurnMeta("【第 5 轮 · 对局 run_1】\\n## 现在的界面\\n程序判断的界面类型:spotlight_replace");
const prepareOpening = core.parseTurnMeta("【第 6 轮 · 新回合 · 对局 run_1】\\n## 当前界面\\n程序判断的界面类型:prepare");
const endedTurn = core.parseTurnMeta("【对局结束】\\n结果:胜利");
const pausedTurn = core.parseTurnMeta("【对局已暂停】\\n程序不再操作游戏");

const state = {{}};
const t1 = core.shouldAutoConsultAdvisor(openingStrategic, cfg, state);
state.lastScreen = openingStrategic.screen;
state.lastAdvisedScreen = openingStrategic.screen;
state.lastAdvisedTurn = openingStrategic.turn;

const t2 = core.shouldAutoConsultAdvisor(sameTurnRetry, cfg, state);
const t3 = core.shouldAutoConsultAdvisor(nextTurnSameScreen, cfg, state);
const t4 = core.shouldAutoConsultAdvisor(popupStrategic, cfg, state);
const t5 = core.shouldAutoConsultAdvisor(prepareOpening, cfg, state);
const t6 = core.shouldAutoConsultAdvisor(endedTurn, cfg, state);
const t7 = core.shouldAutoConsultAdvisor(pausedTurn, cfg, state);

const toolCases = {{
  native: core.extractCwagentTool("mcp__cwagent__start_run"),
  adapterDirect: core.extractCwagentTool("cwagent_wait"),
  adapterProxy: core.extractCwagentTool("mcp", {{ server: "cwagent", tool: "act" }}),
  ownAdvisorTool: core.extractCwagentTool("cwagent_ask_advisor"),
  unrelated: core.extractCwagentTool("bash", {{ command: "ls" }}),
}};

const intentCases = {{
  skill: core.isExplicitCwagentPrompt("/skill:cwagent-play A8-1"),
  slashCmd: core.isExplicitCwagentPrompt("/cwagent-play"),
  repoMention: core.isExplicitCwagentPrompt("cwagent 这个仓库的 README 有个错别字,改一下"),
  chineseMention: core.isExplicitCwagentPrompt("帮我看看货币战争代码里的注释"),
  mcpMention: core.isExplicitCwagentPrompt("请解释一下 mcp__cwagent__status 的返回值"),
  normalCoding: core.isExplicitCwagentPrompt("fix the failing unit test in auth.py"),
}};

const urlCases = {{
  stripWaitKeepAgent: core.normalizeBaseMcpUrl("http://127.0.0.1:8770/mcp?wait=1800&agent=pi"),
  addDefaultAgent: core.normalizeBaseMcpUrl("http://127.0.0.1:8770/mcp"),
  keepCustomAgent: core.normalizeBaseMcpUrl("http://127.0.0.1:8770/mcp?agent=pi-2&wait=600"),
  rootPath: core.normalizeBaseMcpUrl("http://127.0.0.1:8770"),
}};

const thinkingCases = {{
  nonReasoning: core.extractSupportedThinkingLevels(false),
  defaultReasoning: core.extractSupportedThinkingLevels(true),
  opusStyle: core.extractSupportedThinkingLevels(true, {{ xhigh: "xhigh", max: "max" }}),
  kimiStyle: core.extractSupportedThinkingLevels(true, {{
    off: null, minimal: null, low: "low", medium: null, high: "high", xhigh: null, max: "max",
  }}),
}};

const timeoutCases = {{
  defaultMs: core.normalizeConfig({{}}).advisorTimeoutMs,
  customMs: core.normalizeConfig({{ advisorTimeoutMs: 45000 }}).advisorTimeoutMs,
  invalidMs: core.normalizeConfig({{ advisorTimeoutMs: 100 }}).advisorTimeoutMs,
}};

const strategicQ = core.buildAutoAdvisorQuestion("strategy_choice", "strategic");
const chooserQ = core.buildAutoAdvisorQuestion("garden", "chooser");

const sseParsed = core.parseMcpRpcResponse(
  'event: message\\ndata: {{"jsonrpc":"2.0","id":1,"result":{{"content":[{{"type":"text","text":"ok"}}]}}}}\\n\\n'
);

console.log(JSON.stringify({{
  screenRoles: core.SCREEN_ROLES,
  screenNames: core.SCREEN_NAMES,
  triggers: [t1, t2, t3, t4, t5, t6, t7],
  meta: {{ openingStrategic, endedTurn, pausedTurn }},
  toolCases,
  intentCases,
  urlCases,
  thinkingCases,
  timeoutCases,
  strategicQ,
  chooserQ,
  sseOk: Boolean(sseParsed && sseParsed.result),
}}));
"""
    out = _run_node_ts(script)

    # core.ts 中的界面→决策层映射必须与后端 API 模式 screens.py 完全一致
    assert out["screenRoles"] == screens.ROLES
    assert out["screenNames"] == screens.SCREEN_NAMES
    assert out["triggers"] == [True, False, False, True, False, False, False]
    assert out["meta"]["openingStrategic"] == {
        "turn": 3,
        "opening": True,
        "runId": "run_1",
        "screen": "strategy_choice",
        "role": "strategic",
        "ended": False,
        "paused": False,
        "waiting": False,
    }
    assert out["meta"]["endedTurn"]["ended"] is True
    assert out["meta"]["pausedTurn"]["paused"] is True
    assert out["toolCases"] == {
        "native": "start_run",
        "adapterDirect": "wait",
        "adapterProxy": "act",
        "ownAdvisorTool": None,
        "unrelated": None,
    }
    assert out["intentCases"] == {
        "skill": True,
        "slashCmd": True,
        "repoMention": False,
        "chineseMention": False,
        "mcpMention": False,
        "normalCoding": False,
    }
    assert out["urlCases"] == {
        "stripWaitKeepAgent": "http://127.0.0.1:8770/mcp?agent=pi",
        "addDefaultAgent": "http://127.0.0.1:8770/mcp?agent=pi",
        "keepCustomAgent": "http://127.0.0.1:8770/mcp?agent=pi-2",
        "rootPath": "http://127.0.0.1:8770/mcp?agent=pi",
    }
    assert out["thinkingCases"] == {
        "nonReasoning": ["off"],
        "defaultReasoning": ["off", "minimal", "low", "medium", "high"],
        "opusStyle": ["off", "minimal", "low", "medium", "high", "xhigh", "max"],
        "kimiStyle": ["low", "high", "max"],
    }
    assert out["timeoutCases"] == {
        "defaultMs": 180000,
        "customMs": 45000,
        "invalidMs": 180000,
    }
    assert "投资策略" in out["strategicQ"] and "战略层" in out["strategicQ"]
    assert "奇兽花园" in out["chooserQ"] and "选择层" in out["chooserQ"]
    assert out["sseOk"] is True


def test_core_ts_against_real_mcp_server(mcp_server, tmp_path):
    """验证扩展直调 rules / snapshot / status / hook 时携带 agent=pi,不会在后端多出「未命名」agent。"""
    core_uri = (INTEGRATION_DIR / "extensions" / "cwagent" / "core.ts").as_uri()
    BRIDGE.begin(threading.Event())
    try:
        script = f"""
import * as core from {json.dumps(core_uri)};

const directUrl = core.normalizeBaseMcpUrl({json.dumps(mcp_server + "?wait=1800&agent=pi")});

async function callMcp(name, args) {{
  const resp = await fetch(directUrl, {{
    method: "POST",
    headers: {{
      "Content-Type": "application/json",
      "Accept": "application/json, text/event-stream",
    }},
    body: JSON.stringify({{
      jsonrpc: "2.0",
      id: 1,
      method: "tools/call",
      params: {{ name, arguments: args }},
    }}),
  }});
  const raw = await resp.text();
  const rpc = core.parseMcpRpcResponse(raw);
  const text = rpc?.result?.content?.find((c) => c.type === "text")?.text ?? "";
  return {{ status: resp.status, text }};
}}

const st = await callMcp("status", {{}});
const snap = await callMcp("snapshot", {{}});
const claim = await callMcp("hook", {{ event: "tool", session: "pi-session-A" }});
const stopA = await callMcp("hook", {{ event: "stop", session: "pi-session-A" }});
const stopB = await callMcp("hook", {{ event: "stop", session: "pi-session-B" }});
console.log(JSON.stringify({{ directUrl, st, snap, claim, stopA, stopB }}));
"""
        out = _run_node_ts(script)
        assert out["directUrl"].endswith("/mcp?agent=pi")
        assert out["st"]["status"] == 200
        assert out["snap"]["status"] == 200
        assert out["claim"]["status"] == 200
        stop_a = json.loads(out["stopA"]["text"])
        stop_b = json.loads(out["stopB"]["text"])
        assert "货币战争对局还在进行" in stop_a["hookSpecificOutput"]["additionalContext"]
        assert stop_b == {}

        # 直调 /mcp 后 agents.json 中应只记入 pi,不应多出「未命名」
        agents_data = json.loads((tmp_path / "agents.json").read_text(encoding="utf-8"))
        assert list(agents_data.keys()) == ["pi"]
    finally:
        BRIDGE.end("stopped")


def test_extract_thinking_levels_and_models_json(tmp_path, monkeypatch):
    """验证 extract_thinking_levels 与 Pi getSupportedThinkingLevels 一致,并支持读取 models.json 与 modelOverrides。"""
    from cwagent.server import pi_config

    assert pi_config.extract_thinking_levels(False, None) == []
    assert pi_config.extract_thinking_levels(True, None) == ["off", "minimal", "low", "medium", "high"]
    # 仅显式声明 opt-in 档位(如 anthropic/claude-opus-5)时,off..high 仍默认保留
    assert pi_config.extract_thinking_levels(True, {"xhigh": "xhigh", "max": "max"}) == [
        "off",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ]
    # 显式映射为 null 的档位隐藏,其余 off..high 默认保留
    assert pi_config.extract_thinking_levels(
        True,
        {"off": None, "minimal": None, "low": "low", "medium": None, "high": "high", "xhigh": None, "max": "max"},
    ) == ["low", "high", "max"]
    assert pi_config.extract_thinking_levels(True, {"off": None, "minimal": None}) == ["low", "medium", "high"]

    agent_dir = tmp_path / ".pi" / "agent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "models-store.json").write_text(
        json.dumps(
            {
                "anthropic": {
                    "models": [
                        {
                            "id": "claude-opus-5",
                            "name": "Claude Opus 5",
                            "reasoning": True,
                            "input": ["text", "image"],
                            "thinkingLevelMap": {"xhigh": "xhigh", "max": "max"},
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (agent_dir / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "anthropic": {
                        "modelOverrides": {
                            "claude-opus-5": {
                                "thinkingLevelMap": {"off": None, "minimal": None},
                            }
                        }
                    },
                    "my-proxy": {
                        "models": [
                            {
                                "id": "custom-vision",
                                "name": "Custom Vision",
                                "reasoning": True,
                                "input": ["text", "image"],
                                "thinkingLevelMap": {"max": "max"},
                            },
                            {
                                "type": "image",
                                "id": "img-gen",
                                "name": "Image Gen",
                            },
                        ]
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(pi_config, "_find_pi_binary", lambda _d: None)
    pi_config._models_cache.clear()
    by_id = {m["id"]: m for m in pi_config.list_pi_models(agent_dir, use_cache=False)}
    # 合并 modelOverrides 后:off/minimal 被隐藏,low/medium/high 默认保留,xhigh/max 沿用原映射
    assert by_id["anthropic/claude-opus-5"]["thinking_levels"] == ["low", "medium", "high", "xhigh", "max"]
    # 自定义 chat 模型被读取,非 chat(image)模型不进入列表
    assert by_id["my-proxy/custom-vision"]["vision"] is True
    assert by_id["my-proxy/custom-vision"]["thinking_levels"] == ["off", "minimal", "low", "medium", "high", "max"]
    assert "my-proxy/img-gen" not in by_id


def test_pi_config_api_and_cascading_thinking(tmp_path, monkeypatch):
    """验证后端 /api/pi/config 读写、逐模型思考档位级联与 Pi 未连接前的 external-agents 持久化。"""
    from fastapi.testclient import TestClient

    from cwagent.llm.external import AgentBook
    from cwagent.server import pi_config

    agent_dir = tmp_path / ".pi" / "agent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "models-store.json").write_text(
        json.dumps(
            {
                "kimi-coding": {
                    "models": [
                        {
                            "id": "k3.2-flash",
                            "name": "Kimi K3.2 Flash",
                            "reasoning": True,
                            "input": ["text", "image"],
                            "thinkingLevelMap": {
                                "off": None,
                                "minimal": None,
                                "low": "low",
                                "medium": None,
                                "high": "high",
                                "xhigh": None,
                                "max": "max",
                            },
                        }
                    ]
                },
                "minimax-cn": {
                    "models": [
                        {
                            "id": "MiniMax-M4",
                            "name": "MiniMax-M4",
                            "reasoning": True,
                            "input": ["text", "image"],
                            "thinkingLevelMap": {
                                "off": None,
                                "minimal": None,
                                "low": "low",
                                "medium": "medium",
                                "high": "high",
                                "xhigh": "xhigh",
                                "max": "max",
                            },
                        },
                        {
                            "id": "MiniMax-Plain",
                            "name": "Plain",
                            "reasoning": False,
                            "input": ["text"],
                        },
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    monkeypatch.delenv("CWAGENT_PI_CONFIG", raising=False)
    monkeypatch.setattr(pi_config, "_find_pi_binary", lambda _d: None)
    pi_config._models_cache.clear()

    agents_file = tmp_path / "agents.json"
    app = create_app(
        config_store=ConfigStore(tmp_path / "c.yaml"),
        knowledge_path=tmp_path / "none.sqlite",
        templates_dir=tmp_path / "tpl",
        web_dist=tmp_path / "dist",
        runs_dir=tmp_path / "runs",
        memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"),
        device_factory=None,
        agents_file=agents_file,
    )
    with TestClient(app) as client:
        r = client.get("/api/pi/config")
        assert r.status_code == 200
        cfg = r.json()
        assert cfg["available"] is True
        by_id = {m["id"]: m for m in cfg["models"]}
        assert by_id["kimi-coding/k3.2-flash"]["thinking_levels"] == ["low", "high", "max"]
        assert by_id["minimax-cn/MiniMax-M4"]["thinking_levels"] == ["low", "medium", "high", "xhigh", "max"]
        assert by_id["minimax-cn/MiniMax-Plain"]["thinking_levels"] == []

        # Pi 从未连上 MCP 时在网页端保存双模型,也必须写入 external_agents.json 供后续对局记录使用
        r2 = client.put(
            "/api/pi/config",
            json={
                "executor_model": "kimi-coding/k3.2-flash",
                "executor_thinking": "low",
                "advisor_model": "minimax-cn/MiniMax-M4",
                "advisor_thinking": "xhigh",
                "advisor_roles": ["strategic", "chooser"],
                "advisor_on_demand": False,
            },
        )
        assert r2.status_code == 200
        saved = r2.json()
        assert saved["executor_model"] == "kimi-coding/k3.2-flash"
        assert saved["executor_thinking"] == "low"
        assert saved["advisor_model"] == "minimax-cn/MiniMax-M4"
        assert saved["advisor_thinking"] == "xhigh"
        assert saved["advisor_roles"] == ["strategic", "chooser"]
        assert saved["advisor_on_demand"] is False

        ext_agents = client.get("/api/external-agents").json()
        pi_entry = next(a for a in ext_agents if a["name"] == "pi")
        assert pi_entry["model"] == "kimi-coding/k3.2-flash + minimax-cn/MiniMax-M4"
        assert pi_entry["effort"] == "low / xhigh"

        # 模拟之后 Pi 首次通过 MCP 连上(agents.seen("pi")),已保存的模型与思考强度不得被清空
        book = AgentBook(agents_file)
        book.seen("pi")
        assert book.get("pi")["model"] == "kimi-coding/k3.2-flash + minimax-cn/MiniMax-M4"
        assert book.get("pi")["effort"] == "low / xhigh"

        on_disk = json.loads((agent_dir / "extensions" / "cwagent" / "config.json").read_text(encoding="utf-8"))
        assert on_disk["executorModel"] == "kimi-coding/k3.2-flash"
        assert on_disk["executorThinking"] == "low"
        assert on_disk["advisorModel"] == "minimax-cn/MiniMax-M4"
        assert on_disk["advisorThinking"] == "xhigh"
        assert on_disk["advisorOnDemand"] is False

        bad = client.put("/api/pi/config", json={"executor_model": "bad-format"})
        assert bad.status_code == 400


def test_install_keeps_file_mode_symlink_and_extra_settings(tmp_path):
    agent_dir = tmp_path / "agent"
    agent_dir.mkdir()
    real = tmp_path / "dotfiles.json"
    real.write_text('{"mcpServers":{"other":{"url":"u","headers":{"Authorization":"t"}}}}', encoding="utf-8")
    link = agent_dir / "mcp.json"
    if os.name == "nt":
        link = real = agent_dir / "mcp.json"
        real.write_text('{"mcpServers":{"other":{"url":"u"}}}', encoding="utf-8")
    else:
        real.chmod(0o600)
        link.symlink_to(real)

    def run():
        install_mod.install(mcp_url="http://127.0.0.1:8770/mcp?agent=pi&wait=1800", timeout=1920, agent_dir=agent_dir)

    run()
    assert set(json.loads(real.read_text(encoding="utf-8"))["mcpServers"]) == {"other", "cwagent"}
    if os.name != "nt":
        assert link.is_symlink()
        assert real.stat().st_mode & 0o777 == 0o600

    cfg = agent_dir / "extensions" / "cwagent" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    cfg.write_text(json.dumps({**data, "advisorTimeoutMs": 300000}), encoding="utf-8")
    run()
    assert json.loads(cfg.read_text(encoding="utf-8"))["advisorTimeoutMs"] == 300000


def test_builtin_model_levels_come_from_pi_rpc(tmp_path, monkeypatch):
    """models-store.json 为空时内置模型只能问 Pi:档位要按它给的 thinkingLevelMap 算,不能只列默认档位。"""
    from cwagent.server import pi_config

    (tmp_path / "models-store.json").write_text("{}", encoding="utf-8")
    (tmp_path / "models.json").write_text(
        json.dumps({"providers": {"mine": {"models": [{"id": "m1"}]}}}), encoding="utf-8")
    opus = {"id": "claude-opus-5", "provider": "anthropic", "name": "Claude Opus 5", "reasoning": True,
            "input": ["text", "image"], "thinkingLevelMap": {"off": None, "xhigh": "xhigh", "max": "max"}}
    rpc = "\n".join([
        "启动提示", '{"type":"event"}',
        json.dumps({"type": "response", "command": "get_available_models", "success": True,
                    "data": {"models": [{"id": "m1", "provider": "mine"}, opus]}}),
    ])
    table = "provider   model  context  max-out  thinking  images\nanthropic  claude-opus-5  1M  128K  yes  yes\n"
    replies = {"rpc": rpc, "table": table}
    monkeypatch.setattr(pi_config, "_find_pi_binary", lambda _d: "pi")
    monkeypatch.setattr(pi_config, "_run_pi",
                        lambda _b, _d, args, stdin="": replies["rpc" if "rpc" in args else "table"])

    # 第一次就要有内置模型,不能先只给自定义模型
    models = pi_config.list_pi_models(tmp_path, use_cache=False)
    assert [m["id"] for m in models] == ["anthropic/claude-opus-5", "mine/m1"]
    assert models[0]["thinking_levels"] == ["minimal", "low", "medium", "high", "xhigh", "max"]

    replies["rpc"] = ""   # RPC 用不了时退回表格
    models = pi_config.list_pi_models(tmp_path, use_cache=False)
    assert models[0]["thinking_levels"] == ["off", "minimal", "low", "medium", "high"]

    replies["table"] = ""   # Pi 完全没回答时至少给出自定义模型
    assert [m["id"] for m in pi_config.list_pi_models(tmp_path, use_cache=False)] == ["mine/m1"]


def test_run_record_follows_pi_config_file(tmp_path, monkeypatch):
    """用安装脚本或 /cwagent 选的模型没经过网页,取局面时也要写进对局记录;没选执行模型时不能只写顾问。"""
    from types import SimpleNamespace

    from cwagent.llm.external import AgentBook
    from cwagent.server.runs import PlayController

    cfg = tmp_path / "config.json"
    monkeypatch.setenv("CWAGENT_PI_CONFIG", str(cfg))
    monkeypatch.setattr(BRIDGE, "status", lambda: {"active": True})
    monkeypatch.setattr(BRIDGE, "agent", "")
    monkeypatch.setattr(BRIDGE, "agent_model", "")
    metas: list[dict] = []
    player = PlayController.__new__(PlayController)
    player.agents = AgentBook(tmp_path / "agents.json")
    player._runner = SimpleNamespace(trace=SimpleNamespace(meta=lambda **kw: metas.append(kw)))

    cfg.write_text(json.dumps({"advisorModel": "a/adv", "advisorThinking": "high"}), encoding="utf-8")
    player.bind_agent("pi")
    player.bind_agent("pi")   # 配置没变:不重复写
    cfg.write_text(json.dumps({"executorModel": "a/exec", "executorThinking": "low"}), encoding="utf-8")
    player.bind_agent("pi")   # 对局中用 /cwagent 换了模型
    assert metas == [
        {"agent": "pi", "model": "Pi 当前模型 + a/adv", "effort": "默认 / high"},
        {"agent": "pi", "model": "a/exec", "effort": "low"},
    ]

    cfg.unlink()   # Pi 在另一台电脑上:本机没有配置,保留网页上填的
    player.bind_agent("pi")
    assert len(metas) == 2
    assert player.agents.get("pi")["model"] == "a/exec"

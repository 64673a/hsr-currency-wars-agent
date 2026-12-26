"""Pi 集成测试:install.py、TypeScript 核心逻辑与真实 /mcp 端点交互。"""

from __future__ import annotations

import importlib.util
import json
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
        "mcpUrl": "http://192.168.0.200:8770/mcp",
        "executorModel": "kimi-coding/k3.2-flash",
        "executorThinking": "",
        "advisorModel": "kimi-coding/k3.1-pro",
        "advisorThinking": "xhigh",
        "advisorRoles": ["strategic", "chooser"],
        "advisorOnDemand": True,
        "autoContinue": True,
    }

    # 重装不传 --executor / --advisor 应保留原配置
    install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir)])
    ext_cfg2 = json.loads((agent_dir / "extensions" / "cwagent" / "config.json").read_text(encoding="utf-8"))
    assert ext_cfg2["mcpUrl"] == "http://127.0.0.1:8770/mcp"
    assert ext_cfg2["executorModel"] == "kimi-coding/k3.2-flash"
    assert ext_cfg2["advisorModel"] == "kimi-coding/k3.1-pro"
    assert ext_cfg2["advisorRoles"] == ["strategic", "chooser"]

    # --no-extension 应移除扩展目录
    install_mod.main(["--url", "http://127.0.0.1:8770", "--agent-dir", str(agent_dir), "--no-extension"])
    assert not (agent_dir / "extensions" / "cwagent").exists()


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
  skill: core.isCwagentIntentPrompt("/skill:cwagent-play A8-1"),
  chinese: core.isCwagentIntentPrompt("帮我打一局货币战争"),
  mcpTool: core.isCwagentIntentPrompt("请调用 mcp__cwagent__status"),
  normalCoding: core.isCwagentIntentPrompt("fix the failing unit test in auth.py"),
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
        "chinese": True,
        "mcpTool": True,
        "normalCoding": False,
    }
    assert "投资策略" in out["strategicQ"] and "战略层" in out["strategicQ"]
    assert "奇兽花园" in out["chooserQ"] and "选择层" in out["chooserQ"]
    assert out["sseOk"] is True


def test_core_ts_against_real_mcp_server(mcp_server):
    """验证 Pi 扩展发出的无状态 Streamable HTTP JSON-RPC 能与真实 cwagent /mcp 正常通信。"""
    core_uri = (INTEGRATION_DIR / "extensions" / "cwagent" / "core.ts").as_uri()
    BRIDGE.begin(threading.Event())
    try:
        script = f"""
import * as core from {json.dumps(core_uri)};

async function callMcp(name, args) {{
  const resp = await fetch({json.dumps(mcp_server)}, {{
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
const claim = await callMcp("hook", {{ event: "tool", session: "pi-session-A" }});
const stopA = await callMcp("hook", {{ event: "stop", session: "pi-session-A" }});
const stopB = await callMcp("hook", {{ event: "stop", session: "pi-session-B" }});
console.log(JSON.stringify({{ st, claim, stopA, stopB }}));
"""
        out = _run_node_ts(script)
        assert out["st"]["status"] == 200
        assert out["claim"]["status"] == 200
        stop_a = json.loads(out["stopA"]["text"])
        stop_b = json.loads(out["stopB"]["text"])
        assert "货币战争对局还在进行" in stop_a["hookSpecificOutput"]["additionalContext"]
        assert stop_b == {}
    finally:
        BRIDGE.end("stopped")


def test_pi_config_api_and_cascading_thinking(tmp_path, monkeypatch):
    """验证后端 /api/pi/config 读写、逐模型思考档位级联与 external-agents 同步。"""
    from fastapi.testclient import TestClient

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
                            "thinkingLevelMap": {"off": None, "low": "low", "medium": None, "high": "high", "max": "max"},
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
    with TestClient(app) as client:
        r = client.get("/api/pi/config")
        assert r.status_code == 200
        cfg = r.json()
        assert cfg["available"] is True
        by_id = {m["id"]: m for m in cfg["models"]}
        assert by_id["kimi-coding/k3.2-flash"]["thinking_levels"] == ["off", "low", "high", "max"]
        assert by_id["minimax-cn/MiniMax-M4"]["thinking_levels"] == ["off", "low", "medium", "high", "xhigh", "max"]
        assert by_id["minimax-cn/MiniMax-Plain"]["thinking_levels"] == []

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

        on_disk = json.loads((agent_dir / "extensions" / "cwagent" / "config.json").read_text(encoding="utf-8"))
        assert on_disk["executorModel"] == "kimi-coding/k3.2-flash"
        assert on_disk["executorThinking"] == "low"
        assert on_disk["advisorModel"] == "minimax-cn/MiniMax-M4"
        assert on_disk["advisorThinking"] == "xhigh"
        assert on_disk["advisorOnDemand"] is False

        bad = client.put("/api/pi/config", json={"executor_model": "bad-format"})
        assert bad.status_code == 400

import time

import pytest
from fastapi.testclient import TestClient

from cwagent.config import ConfigStore
from cwagent.knowledge.build import build
from cwagent.knowledge.db import write
from cwagent.memory import MemoryStore
from cwagent.server import create_app
from tests.fixtures.official_sample import config, lineup


@pytest.fixture
def env(tmp_path):
    kpath = tmp_path / "knowledge.sqlite"
    write(kpath, build(config(), [lineup()]), {})
    tpl = tmp_path / "templates"
    (tpl / "roles").mkdir(parents=True)
    (tpl / "roles" / "1001.png").write_bytes(b"png")
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    calls = []

    def fake_sync(**kw):
        calls.append(kw)
        kw["progress"]("config", "拉取静态配置")
        return {"counts": {"roles": 2}}

    store = ConfigStore(tmp_path / "config.yaml")
    app = create_app(config_store=store, knowledge_path=kpath, templates_dir=tpl, web_dist=dist,
                     memory_store=MemoryStore(tmp_path / "memories.yaml", tmp_path / "memory.sqlite"),
                     sync_fn=fake_sync)
    return TestClient(app), store, calls


def test_status_and_knowledge(env):
    client, _, _ = env
    s = client.get("/api/status").json()
    assert s["knowledge"]["season_id"] == "2" and s["providers"] == 0
    kinds = client.get("/api/knowledge/meta").json()["kinds"]
    assert {"kind": "roles", "name": "角色"} in kinds

    data = client.get("/api/knowledge/roles", params={"q": "甲"}).json()
    assert data["total"] == 1 and data["items"][0]["icon"] == "/templates/roles/1001.png"
    assert client.get("/api/knowledge/roles/1002").json()["icon"].startswith("https://")  # 没有本地图标时用远程地址
    listed = {i["id"]: i["icon"] for i in client.get("/api/knowledge/roles").json()["items"]}
    assert listed["1002"].startswith("https://")  # 列表也一样
    assert client.get("/api/knowledge/traits/200402").json()["layers"][0]["count"] == 2
    assert client.get("/api/knowledge/nope").status_code == 404
    assert client.get("/api/knowledge/roles/9999").status_code == 404
    assert client.get("/templates/roles/1001.png").content == b"png"
    guides = client.get("/api/guides").json()   # 开局可指定的攻略,编号和模型看到的一致
    assert guides and guides[0]["code"] == "G1" and {"id", "title", "carries", "traits"} <= set(guides[0])


def test_sync_job(env):
    client, store, calls = env
    assert client.post("/api/knowledge/sync", json={"max_lineups": 5}).status_code == 202
    for _ in range(50):
        state = client.get("/api/knowledge/sync").json()
        if not state["running"]:
            break
        time.sleep(0.02)
    assert state["result"] == {"counts": {"roles": 2}} and state["error"] is None
    assert any("拉取静态配置" in line for line in state["log"])
    assert calls[0]["max_lineups"] == 5 and calls[0]["templates"] is True


def test_providers_and_models(env, monkeypatch):
    client, store, _ = env
    body = {"name": "ds", "format": "openai", "base_url": "https://api.example.com/", "api_key": "sk-1234567890abc"}
    r = client.post("/api/providers", json=body)
    assert r.status_code == 201 and r.json()["api_key"] == "sk-1…0abc" and r.json()["has_key"]
    assert client.post("/api/providers", json=body).status_code == 400  # 重名
    assert client.post("/api/providers", json={**body, "name": "x", "format": "nope"}).status_code == 422

    # 提交掩码表示沿用原 key
    r = client.put("/api/providers/ds", json={**body, "api_key": "sk-1…0abc", "base_url": "https://b.example.com"})
    assert r.status_code == 200 and store.load().provider("ds").api_key == "sk-1234567890abc"
    assert client.put("/api/providers/nope", json=body).status_code == 404

    m = {"name": "flash", "provider": "ds", "model": "flash", "extra_body": {"reasoning_effort": "high"}}
    assert client.post("/api/models", json=m).status_code == 201
    assert client.post("/api/models", json={**m, "name": "y", "provider": "nope"}).status_code == 400
    assert client.get("/api/providers").json()[0]["models"] == ["flash"]
    assert client.delete("/api/providers/ds").status_code == 400  # 仍被使用

    r = client.put("/api/config", json={"roles": {"tactical": "flash"}, "agent": {"use_guides": False}})
    assert r.status_code == 200 and r.json()["roles"]["tactical"] == "flash" and not r.json()["agent"]["use_guides"]
    assert client.put("/api/config", json={"roles": {"tactical": "nope"}}).status_code == 400

    r = client.put("/api/models/flash", json={**m, "name": "flash2"})
    assert r.status_code == 200 and client.get("/api/config").json()["roles"]["tactical"] == "flash2"

    # 连通性测试和模型列表:替换掉真实网络请求
    monkeypatch.setattr("cwagent.llm.check_profile", lambda ep: {"ok": True, "model": ep.model})
    assert client.post("/api/models/flash2/test").json() == {"ok": True, "model": "flash"}
    assert client.post("/api/models/nope/test").status_code == 404

    from cwagent.llm import LLMError, ModelInfo
    monkeypatch.setattr("cwagent.llm.list_models", lambda p: [ModelInfo(id="flash"), ModelInfo(id="pro")])
    assert [x["id"] for x in client.get("/api/providers/ds/models").json()] == ["flash", "pro"]

    def boom(p):
        raise LLMError("not found", status=404)
    monkeypatch.setattr("cwagent.llm.list_models", boom)
    assert client.get("/api/providers/ds/models").status_code == 502

    assert client.delete("/api/models/flash2").status_code == 204
    assert client.delete("/api/providers/ds").status_code == 204
    assert client.get("/api/providers").json() == []


def test_provider_opencode_option_roundtrip(env):
    client, store, _ = env
    body = {"name": "gateway", "format": "openai", "base_url": "https://gateway.example.com/v1",
            "api_key": "sk-test-key-12345", "opencode_go": True}
    saved = client.post("/api/providers", json=body)
    assert saved.status_code == 201 and saved.json()["opencode_go"] is True
    assert client.get("/api/providers").json()[0]["opencode_go"] is True
    assert store.load().provider("gateway").opencode_go is True
    updated = client.put("/api/providers/gateway", json={**body, "api_key": "", "opencode_go": False})
    assert updated.status_code == 200 and updated.json()["opencode_go"] is False
    assert store.load().provider("gateway").api_key == body["api_key"]


def test_memories(env):
    client, _, _ = env
    body = {"kind": "打法", "title": "绯英叠层", "content": "奖励节点单挂", "status": "approved",
            "triggers": {"entities": ["绯英"], "nodes": ["reward"]}}
    created = client.post("/api/memories", json=body).json()
    assert created["origin"] == "本机" and created["id"].startswith("m-")
    r = client.post("/api/memories/preview", json={"entities": ["绯英"], "layer": "战术"}).json()
    assert r["items"][0]["title"] == "绯英叠层" and "绯英叠层" in r["prompt"]
    rejected = client.post(f"/api/memories/{created['id']}/status", json={"status": "rejected"}).json()
    assert rejected["status"] == "rejected"
    assert client.post("/api/memories/preview", json={"entities": ["绯英"]}).json()["items"] == []
    assert client.post(f"/api/memories/{created['id']}/status", json={"status": "bad"}).status_code == 400
    updated = client.put(f"/api/memories/{created['id']}", json={**rejected, "title": "新标题"}).json()
    assert updated["title"] == "新标题"
    assert len(client.get("/api/memories", params={"status": "rejected"}).json()) == 1
    assert client.post("/api/memories", json={"kind": "瞎写", "title": "x", "content": "y"}).status_code == 422


def test_spa_and_unknown_api(env):
    client, _, _ = env
    assert client.get("/").text == "<html>app</html>"
    assert client.get("/settings").text == "<html>app</html>"  # 前端路由
    assert client.get("/favicon.svg").text == "<svg/>"
    assert client.get("/api/nope").status_code == 404
    assert client.get("/../config.yaml").status_code in (200, 404) and "api_key" not in client.get("/../config.yaml").text


def test_without_knowledge(tmp_path):
    app = create_app(config_store=ConfigStore(tmp_path / "c.yaml"), knowledge_path=tmp_path / "none.sqlite",
                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "nodist",
                     memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"))
    client = TestClient(app)
    assert client.get("/api/knowledge/roles").json() == {"total": 0, "items": [], "synced": False}
    assert client.get("/api/guides").json() == []
    assert client.get("/api/status").json()["knowledge"] == {}
    assert "前端还没有构建" in client.get("/").json()["message"]



def test_runs_and_play(tmp_path):
    import json

    runs = tmp_path / "runs"
    d = runs / "20261114-092016_deepseek-flash"
    (d / "shots").mkdir(parents=True)
    (d / "shots" / "0001.jpg").write_bytes(b"jpg")
    rows = [
        {"step": 1, "screen": "prepare", "shot": "shots/0001.jpg", "texts": ["(0.245,0.072) 1-9", "(0.5,0.5) 出战"],
         "decision": {"analysis": "出战"}, "actions": ["点击「出战」"]},
        {"step": 2, "screen": "other", "texts": ["(0.245,0.07) 1-30%", "(0.5,0.2) 挑战失败"], "actions": []},
        {"step": 3, "screen": "settlement", "node": None, "texts": ["(0.5,0.2) 挑战失败"], "actions": []},
    ]
    (d / "steps.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n{\"step\": 4",
                                   encoding="utf-8")
    (d / "meta.json").write_text(json.dumps({"profile": "deepseek-flash", "ended_at": "x", "result": "settlement"}),
                                 encoding="utf-8")
    app = create_app(config_store=ConfigStore(tmp_path / "c.yaml"), knowledge_path=tmp_path / "none.sqlite",
                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "dist", runs_dir=runs,
                     memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"), device_factory=None)
    client = TestClient(app)

    [run] = client.get("/api/runs").json()
    assert run["id"] == d.name and run["steps"] == 3 and run["node"] == "1-9"
    assert run["outcome"] == "失败" and run["decisions"] == 1 and run["live"] is False
    steps = client.get(f"/api/runs/{d.name}/steps", params={"after": 0}).json()
    assert [s["step"] for s in steps] == [1, 2, 3] and steps[0]["node"] == "1-9" and steps[1]["node"] is None
    assert client.get(f"/api/runs/{d.name}/steps", params={"after": 1}).json()[0]["step"] == 2
    d0 = runs / "20261114-100000_x"
    d0.mkdir()
    leftover = {"step": 1, "screen": "settlement", "texts": ["(0.5,0.2) 挑战失败"], "actions": []}  # 上一局留下的结算界面
    (d0 / "steps.jsonl").write_text(json.dumps(leftover, ensure_ascii=False) + "\n", encoding="utf-8")
    assert next(r for r in client.get("/api/runs").json() if r["id"] == d0.name)["outcome"] is None
    assert client.get(f"/api/runs/{d.name}/shots/0001.jpg").content == b"jpg"
    assert client.get(f"/api/runs/{d.name}/shots/..%2Fmeta.json").status_code == 404
    assert client.get("/api/runs/nope/steps").status_code == 404

    play = client.get("/api/play").json()
    assert play["available"] is False and play["running"] is False
    assert client.post("/api/play/start", json={}).status_code == 409

    # 删除:进行中的(没有结束时间、跑它的进程还在)不删,路径不对的不碰;进程崩掉的可以删
    from tests.test_streaming import dead_pid, this_process

    (d0 / "meta.json").write_text(json.dumps({"pid": dead_pid()}), encoding="utf-8")
    live = runs / "20261114-110000_live"
    live.mkdir()
    (live / "steps.jsonl").write_text(json.dumps({"step": 1, "screen": "prepare"}) + "\n", encoding="utf-8")
    (live / "meta.json").write_text(json.dumps(this_process()), encoding="utf-8")
    result = client.post("/api/runs/delete", json={"ids": [d0.name, live.name, "..", "nope", d0.name]}).json()
    assert result["deleted"] == [d0.name]
    assert {s["id"]: s["reason"] for s in result["skipped"]} == {live.name: "正在进行", "..": "不存在", "nope": "不存在"}
    assert not d0.exists() and live.exists() and runs.exists()
    assert [r["id"] for r in client.get("/api/runs").json()] == [live.name, d.name]
    assert client.post("/api/runs/delete", json={"ids": []}).status_code == 422


def test_start_prefs(tmp_path):
    """开局表单的值存在后端:只改给出的项,null 删掉,不合法的不收;换一个服务实例(重启)还在。"""
    prefs_file = tmp_path / "start_prefs.json"

    def client():
        return TestClient(create_app(config_store=ConfigStore(tmp_path / "c.yaml"), knowledge_path=tmp_path / "none.sqlite",
                                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "dist", runs_dir=tmp_path / "runs",
                                     memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"),
                                     device_factory=None, prefs_file=prefs_file))

    c = client()
    assert c.get("/api/play/prefs").json() == {}
    r = c.patch("/api/play/prefs", json={"record": True, "guide": "g1", "effort": "profile"})
    assert r.status_code == 200 and r.json() == {"record": True, "guide": "g1", "effort": "profile"}
    assert c.patch("/api/play/prefs", json={"rounds": 3, "guide": None}).json() == {
        "record": True, "effort": "profile", "rounds": 3}
    assert c.patch("/api/play/prefs", json={"rounds": 0}).status_code == 422
    assert c.patch("/api/play/prefs", json={"guide": "x" * 201}).status_code == 422
    assert client().get("/api/play/prefs").json() == {"record": True, "effort": "profile", "rounds": 3}
    prefs_file.write_text("not json", encoding="utf-8")   # 文件坏了当作没选过
    assert c.get("/api/play/prefs").json() == {}


def test_ocr_settings_and_speed_test(env, monkeypatch):
    """文字识别的设置随配置一起读写,保存后新建的识别按它选设备;测速按表单里的设置跑一张测试画面(2026-11-20)。"""
    from cwagent.vision import ocr

    client, store, _ = env
    monkeypatch.setattr(ocr, "_SETTINGS", dict(ocr._SETTINGS))
    assert client.get("/api/config").json()["ocr"] == {"device": "gpu", "adapter": None}
    r = client.put("/api/config", json={"ocr": {"device": "cpu", "adapter": None}})
    assert r.status_code == 200 and r.json()["ocr"]["device"] == "cpu" and store.load().ocr.device == "cpu"
    assert ocr._SETTINGS["device"] == "cpu"
    assert client.put("/api/config", json={"ocr": {"device": "npu"}}).status_code == 422
    # 可选的显卡跟运行的机器有关(CI 的 Windows 虚拟机也能列出一块),这里换成固定的
    from cwagent.server import app as server_app
    from cwagent.vision.adapters import Adapter

    monkeypatch.setattr(server_app, "directml_available", lambda: False)
    assert client.get("/api/ocr").json() == {"adapters": [], "auto": None}
    monkeypatch.setattr(server_app, "directml_available", lambda: True)
    monkeypatch.setattr(server_app, "list_adapters", lambda: [Adapter(0, "核显", 512), Adapter(1, "独显", 16000)])
    assert client.get("/api/ocr").json() == {"adapters": [{"name": "核显", "memory_mb": 512},
                                                          {"name": "独显", "memory_mb": 16000}], "auto": "独显"}
    test = client.post("/api/ocr/test", json={"device": "cpu"}).json()
    assert test["backend"] == "CPU" and test["ms"] > 0


def _github_app(tmp_path, handler):
    import httpx

    store = MemoryStore(tmp_path / "memories.yaml", tmp_path / "memory.sqlite")
    app = create_app(config_store=ConfigStore(tmp_path / "config.yaml"), knowledge_path=tmp_path / "k.sqlite",
                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "dist", memory_store=store,
                     github_transport=httpx.MockTransport(handler))
    return TestClient(app)


def test_version_check(tmp_path, monkeypatch):
    import httpx

    from cwagent import __version__, paths

    monkeypatch.setattr(paths, "is_git_checkout", lambda: False)   # 便携版:和正式发布比

    release = {"tag_name": "v99.0.0", "published_at": "2026-12-05T00:00:00Z", "body": "说明",
               "html_url": "https://github.com/x/y/releases/tag/v99.0.0",
               "assets": [{"name": "pkg.zip", "size": 270_000_000, "browser_download_url": "https://x/pkg.zip"},
                          {"name": "pkg.zip.sha256", "size": 103, "browser_download_url": "https://x/pkg.zip.sha256"}]}
    client = _github_app(tmp_path, lambda request: httpx.Response(200, json=release))
    s = client.get("/api/status").json()
    assert s["version"] == __version__ and s["install"] in ("git", "package")

    r = client.get("/api/version/latest").json()
    assert r["state"] == "newer" and r["latest"] == "99.0.0" and r["size"] == 270_000_000
    assert client.get("/api/status").json()["update"] == {"state": "newer", "latest": "99.0.0", "behind": None}
    assert client.post("/api/update").status_code == 409   # 便携版没有一键更新
    release["tag_name"] = f"v{__version__}"
    assert client.get("/api/version/latest").json()["state"] == "latest"


def test_memory_sync_endpoint(tmp_path, monkeypatch):
    import httpx

    from cwagent import paths

    remote = "- id: m-x\n  kind: 机制\n  title: 远端\n  content: 远端说明\n  status: approved\n"
    client = _github_app(tmp_path, lambda request: httpx.Response(200, text=remote))
    monkeypatch.setattr(paths, "is_git_checkout", lambda: True)
    assert client.post("/api/memories/sync").status_code == 409
    monkeypatch.setattr(paths, "is_git_checkout", lambda: False)
    r = client.post("/api/memories/sync").json()
    assert r["added"] == ["远端"] and [m["title"] for m in client.get("/api/memories").json()] == ["远端"]

def test_update_check_states():
    import httpx

    from cwagent import update
    from cwagent.github import parse_version

    assert parse_version("v0.3.10") == (0, 3, 10) > parse_version("0.3.9") and parse_version("web-latest") is None

    def transport(tag, status=200):
        return httpx.MockTransport(lambda r: httpx.Response(status, json={"tag_name": tag}))

    assert update.check_release("0.3.1", transport=transport("v0.3.1"))["state"] == "latest"
    assert update.check_release("0.4.0", transport=transport("v0.3.1"))["state"] == "ahead"
    with pytest.raises(RuntimeError, match="60 次"):
        update.check_release("0.3.1", transport=transport("", 403))

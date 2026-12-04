"""源码版的检查更新和一键更新:用临时的 git 远端仓库,不连网。"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cwagent import paths, update


def run(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def commit(repo, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    run(repo, "add", "-A")
    run(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """远端(裸仓库)、维护者的工作副本、用户的克隆;程序的项目目录指向用户的克隆。"""
    remote, dev, user = tmp_path / "remote.git", tmp_path / "dev", tmp_path / "user"
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    run(tmp_path, "clone", "-q", str(remote), str(dev))
    commit(dev, {"pyproject.toml": '[project]\nname = "x"\nversion = "0.4.0"\n', "web/a.ts": "1"}, "初始")
    run(dev, "push", "-q", "origin", "HEAD:main")
    run(tmp_path, "clone", "-q", str(remote), str(user))
    monkeypatch.setattr(paths, "root", lambda: user)
    monkeypatch.setattr(paths, "is_git_checkout", lambda: True)
    return dev, user


def test_check_git_states(repos):
    dev, user = repos
    assert update.check_git()["state"] == "latest"

    commit(dev, {"web/a.ts": "2"}, "网页改了")
    commit(dev, {"pyproject.toml": '[project]\nname = "x"\nversion = "0.4.1"\n'}, "版本 0.4.1")
    run(dev, "push", "-q", "origin", "HEAD:main")
    r = update.check_git()
    assert r["state"] == "newer" and r["behind"] == 2 and r["latest"] == "0.4.1"
    assert [c["subject"] for c in r["commits"]] == ["版本 0.4.1", "网页改了"]
    assert r["needs_sync"] and r["web_changed"]

    commit(user, {"local.txt": "x"}, "本地提交")
    assert update.check_git()["state"] == "diverged"


def test_apply_git_pulls_and_schedules_restart(repos, monkeypatch):
    dev, user = repos
    commit(dev, {"web/a.ts": "2"}, "网页改了")
    run(dev, "push", "-q", "origin", "HEAD:main")
    events, plans = [], []
    monkeypatch.setattr(update, "find_uv", lambda: None)
    result = update.apply_git(lambda stage, msg: events.append(stage), stop_play=lambda: events.append("stopped"),
                              shutdown=lambda: events.append("shutdown"), spawn=plans.append,
                              web=lambda progress: False)
    assert (user / "web" / "a.ts").read_text(encoding="utf-8") == "2"
    assert result["to"] != result["from"] and "网页界面还没构建好" in result["warnings"][0]
    assert events[:5] == ["check", "stop", "stopped", "pull", "web"] and events[-1] == "restart"
    plan = plans[0]
    assert plan["argv"][1:3] == ["-m", "cwagent"] and plan["uv"] is None and plan["pid"] > 0
    time.sleep(1.3)
    assert events[-1] == "shutdown"   # 前端读到结果之后才退出

    with pytest.raises(RuntimeError, match="已是最新"):
        update.apply_git(lambda *a: None, stop_play=lambda: None, shutdown=lambda: None, spawn=plans.append)


def test_apply_git_needs_uv_when_dependencies_change(repos, monkeypatch):
    dev, user = repos
    commit(dev, {"uv.lock": "x"}, "依赖")
    run(dev, "push", "-q", "origin", "HEAD:main")
    monkeypatch.setattr(update, "find_uv", lambda: None)
    with pytest.raises(RuntimeError, match="找不到 uv"):
        update.apply_git(lambda *a: None, stop_play=lambda: None, shutdown=lambda: None, spawn=lambda p: None)
    assert not (user / "uv.lock").exists()   # 没拉代码


def test_web_fresh_waits_for_ci_build(repos):
    dev, user = repos
    old = subprocess.run(["git", "rev-parse", "HEAD"], cwd=user, capture_output=True, text=True).stdout.strip()
    commit(user, {"web/a.ts": "3"}, "网页")
    new = subprocess.run(["git", "rev-parse", "HEAD"], cwd=user, capture_output=True, text=True).stdout.strip()
    builds = iter([old, new])
    stages = []
    assert update.update_web(lambda s, m: stages.append(s), download=lambda **kw: {"commit": next(builds)},
                             sleep=lambda s: None)
    assert stages == ["web"]   # 第一次拿到的是旧构建,等了一次
    assert not update.update_web(lambda s, m: None, download=lambda **kw: {"commit": old}, wait=0)
    assert update.update_web(lambda s, m: None, download=lambda **kw: {"commit": "f" * 40}, wait=0)   # 比本地还新


def test_restart_helper_relaunches(tmp_path):
    """restart.py:旧进程已经退出时直接用原来的命令重新启动,输出写到原来的文件。"""
    done = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    out = tmp_path / "serve.log"
    out.write_text("旧的输出\n", encoding="utf-8")
    plan = {"pid": int(done.stdout), "root": str(tmp_path), "cwd": str(tmp_path), "uv": None,
            "argv": [sys.executable, "-c", "print('新的服务')"], "output": "file", "stdout": str(out),
            "fallback_log": str(tmp_path / "fallback.log"), "log": str(tmp_path / "update" / "restart.log")}
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    script = Path(update.__file__).with_name("restart.py")
    subprocess.run([sys.executable, "-I", str(script), str(plan_file)], check=True, timeout=30)
    for _ in range(50):
        if "新的服务" in out.read_text(encoding="utf-8"):
            break
        time.sleep(0.1)
    assert out.read_text(encoding="utf-8").startswith("旧的输出\n") and "新的服务" in out.read_text(encoding="utf-8")
    assert "服务已启动" in (tmp_path / "update" / "restart.log").read_text(encoding="utf-8")

    # 原来的输出文件一直打不开(Windows 上被 cmd 的重定向占着):改写到 data/serve.log,照样启动
    plan.update(stdout=str(tmp_path), output_wait=0.5, argv=[sys.executable, "-c", "print('改写的服务')"])
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    subprocess.run([sys.executable, "-I", str(script), str(plan_file)], check=True, timeout=30)
    fallback = tmp_path / "fallback.log"
    for _ in range(50):
        if fallback.exists() and "改写的服务" in fallback.read_text(encoding="utf-8"):
            break
        time.sleep(0.1)
    assert "改写的服务" in fallback.read_text(encoding="utf-8")


def test_update_endpoint_runs_job(tmp_path, monkeypatch):
    from cwagent.config import ConfigStore
    from cwagent.memory import MemoryStore
    from cwagent.server import create_app

    calls = []

    def fake_apply(progress, *, stop_play, shutdown):
        progress("pull", "拉取代码")
        stop_play()
        shutdown()
        calls.append("applied")
        return {"from": "a", "to": "b", "warnings": []}

    app = create_app(config_store=ConfigStore(tmp_path / "config.yaml"), knowledge_path=tmp_path / "k.sqlite",
                     templates_dir=tmp_path / "tpl", web_dist=tmp_path / "dist",
                     memory_store=MemoryStore(tmp_path / "m.yaml", tmp_path / "m.sqlite"), updater=fake_apply)
    app.state.shutdown = lambda: calls.append("shutdown")
    monkeypatch.setattr(paths, "is_git_checkout", lambda: True)
    client = TestClient(app)
    assert client.post("/api/update").status_code == 202
    for _ in range(50):
        s = client.get("/api/update").json()
        if not s["running"]:
            break
        time.sleep(0.05)
    assert s["result"] == {"from": "a", "to": "b", "warnings": []} and calls == ["shutdown", "applied"]
